"""Authenticated access to the fixed NordicBytes desktop over FjordSeed's own origin."""
import io
import json
import re
import secrets
import select
import tarfile
import threading
import time
from pathlib import Path
from nordic_login import browser_lock, credential_path, run_with_login, save
from functools import lru_cache

from flask import abort, render_template, request, session, Response, redirect, url_for


BROWSER = 'fjordseed-nordicbytes-browser'
# Docker exec transports desktop bytes through the existing Docker connection.
# No published VNC port, client tunnel or network membership is needed.
RELAY = """import os,select,socket
with socket.create_connection(('127.0.0.1',5900),5) as vnc:
    vnc.settimeout(None)
    while True:
        ready,_,_=select.select([0,vnc],[],[],60)
        if not ready: break
        for source in ready:
            data=os.read(0,65536) if source==0 else vnc.recv(65536)
            if not data: raise SystemExit
            if source==0: vnc.sendall(data)
            else:
                while data: data=data[os.write(1,data):]
"""


class Desktop:
    def __init__(self, client):
        job = client.api.exec_create(BROWSER,['python3','-c',RELAY],stdin=True,stderr=False)
        self.stream = client.api.exec_start(job['Id'],socket=True)
        self.socket = self.stream._sock
        self.buffer = bytearray()
        self.socket.settimeout(3)
        self.owner = session['csrf']
        self.token = secrets.token_urlsafe(24)
        self.last_used = time.monotonic()

    def exchange(self, outgoing):
        if outgoing:
            self.socket.sendall(outgoing)
        if select.select([self.socket],[],[],0.15)[0]:
            incoming = self.socket.recv(256*1024)
            if not incoming:
                raise ConnectionError()
            self.buffer.extend(incoming)
        result = bytearray()
        while len(self.buffer)>=8:
            size = int.from_bytes(self.buffer[4:8],'big')
            if self.buffer[0]!=1 or size>4*1024*1024:
                raise ConnectionError()
            if len(self.buffer)<8+size:
                break
            result.extend(self.buffer[8:8+size])
            del self.buffer[:8+size]
        self.last_used = time.monotonic()
        return bytes(result)

    def close(self):
        response = getattr(self.stream, '_response', None)
        if response is not None:
            response.close()
        else:
            self.stream.close()


def register(app, state, runtime, hub):
    lock = threading.Lock()
    desktop = None

    def authorize():
        if not (state.root/'qbit/nordic-seed-check.enabled').is_file():
            abort(404)
        if hub.enabled and hub.current(session.get('hub_uid')).get('hub_role')!='admin':
            abort(403)

    @app.get('/tracker-browser')
    def tracker_browser():
        authorize()
        return browser_page()

    def browser_page(error=None):
        return render_template('tracker_browser.html', csrf=session['csrf'], error=error,
                               automatic=credential_path(state.root).exists())

    @app.post('/tracker-browser/login')
    def change_browser_login():
        authorize()
        with browser_lock:
            if request.form.get('action') == 'remove':
                credential_path(state.root).unlink(missing_ok=True)
            else:
                username = request.form.get('username', '').strip()
                password = request.form.get('password', '')
                if not (0 < len(username) <= 255 and 0 < len(password) <= 1024):
                    return browser_page('Udfyld både brugernavn og adgangskode.'), 400
                try:
                    browser = runtime.client.containers.get(BROWSER)
                    script = Path(__file__).with_name('nordic_browser.py').read_text()
                    result = run_with_login(browser, ['python3', '-c', script, 'validate'],
                                            json.dumps([username, password]).encode())
                    if result.exit_code or result.output.strip() != b'confirmed':
                        raise ValueError()
                except Exception:
                    return browser_page('Kunne ikke bekræfte login og log ud på NordicBytes. Tjek loginoplysningerne og eventuel totrinsbekræftelse.'), 503
                save(state.root, username, password)
        return redirect(url_for('tracker_browser'), code=303)

    @lru_cache(maxsize=180)
    def asset(path):
        browser = runtime.client.containers.get(BROWSER)
        chunks,_ = browser.get_archive('/opt/bin/noVNC/'+path)
        with tarfile.open(fileobj=io.BytesIO(b''.join(chunks))) as tar:
            member, = tar.getmembers()
            if not member.isfile() or member.size>2_000_000:
                abort(404)
            return tar.extractfile(member).read()

    @app.get('/tracker-browser/client/<path:path>')
    def desktop_asset(path):
        authorize()
        if not re.fullmatch(r'(?:core|vendor)/(?:[\w-]+/)*[\w.-]+\.js',path):
            abort(404)
        try:
            return Response(asset(path),mimetype='text/javascript')
        except Exception:
            abort(404)

    @app.post('/api/tracker-browser/open')
    def desktop_open():
        nonlocal desktop
        authorize()
        with lock:
            if desktop:
                if desktop.owner!=session['csrf'] and time.monotonic()-desktop.last_used<60:
                    return {'error':'Serverbrowseren bruges af en anden administrator.'},409
                desktop.close()
                desktop = None
            try:
                desktop = Desktop(runtime.client)
            except Exception:
                return {'error':'FjordSeed kunne ikke åbne serverbrowseren.'},503
            return {'token':desktop.token}

    @app.post('/api/tracker-browser/frame')
    def desktop_frame():
        nonlocal desktop
        authorize()
        with lock:
            if (not desktop or desktop.owner!=session['csrf'] or
                    not secrets.compare_digest(desktop.token,request.headers.get('X-Desktop',''))):
                abort(403)
            try:
                if request.headers.get('X-Close')=='1':
                    desktop.close()
                    desktop = None
                    return '',204
                return Response(desktop.exchange(request.get_data()),mimetype='application/octet-stream')
            except OSError:
                desktop.close()
                desktop = None
                return {'error':'Forbindelsen til serverbrowseren blev lukket.'},503
