import base64
import ipaddress
import io
import json
import math
import os
from pathlib import Path
import re
import secrets
import signal
import threading
import time

from flask import Flask, jsonify, redirect, render_template, request, session, send_file
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.datastructures import FileStorage

from hub import Hub, HubError
from runtime import Runtime
from event_notifier import EventNotifier
from qbit_rpc import share_policy, extra_seed_hours
from trackers import Trackers
from tracker_providers import PROVIDERS
from tracker_history import INTERVAL as HISTORY_INTERVAL
from torrent_meta import torrent_meta, magnet_meta
from rss import Rss,write_snapshot,validate_feed
from rss_gate import RssGate
from benefits import ratio_estimate
from state import State, atomic
from covers import Covers
from storage import Storage
from streaming import Streaming
from manual_package import ManualPackage
from safari_setup import build_userscript, validate_seed_origin


def create_app(root=None, testing=False, runtime_factory=Runtime):
    state = State(root or os.environ.get('FJORDSEED_DATA','/data'))
    manual_package = ManualPackage(state)
    hub = Hub()
    app = Flask(__name__)
    app.config.update(SECRET_KEY=state.secret_path.read_text(), TESTING=testing,
        MAX_CONTENT_LENGTH=4*1024*1024, SESSION_COOKIE_NAME='fjordseed_session',
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax', PERMANENT_SESSION_LIFETIME=28800)
    auth_path = state.root/'auth.json'
    if not hub.enabled and not auth_path.exists():
        password = secrets.token_urlsafe(20)
        atomic(auth_path, json.dumps({'password_hash':generate_password_hash(password)}))
        atomic(state.root/'initial-login.txt', password + '\n')
    runtime = runtime_factory(state)
    stop = threading.Event()
    notifier = EventNotifier(state.root, hub, 'fjordseed')
    trackers = Trackers(state.root, hub, runtime)
    covers = Covers(state.root)
    trackers.benefits.publish_green()
    trackers.benefits.publish_accounting()
    rss = Rss(state.root)
    rss_gate = RssGate(rss,runtime,state,trackers.benefits)
    app.extensions.update(state=state, runtime=runtime, stop=stop, hub=hub, trackers=trackers, rss=rss, covers=covers, event_notifier=notifier)
    from search_routes import register as register_search
    register_search(app, state, runtime)
    failures, auth_lock = {}, threading.Lock()
    allowed_hosts = {'localhost','127.0.0.1'} | set(filter(None, os.environ.get('UI_ALLOWED_HOSTS','').split(',')))

    @app.before_request
    def guard():
        hostname = request.host.split(':')[0]
        if hostname not in allowed_hosts:
            try:
                address = ipaddress.ip_address(hostname)
                allowed = not os.environ.get('UI_ALLOWED_HOSTS') and any(address in ipaddress.ip_network(n)
                    for n in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16'))
            except ValueError:
                allowed = False
            if not allowed:
                return jsonify(error='Ukendt værtsnavn.'), 403
        # Device routes require their own scoped Bearer token, never a browser
        # session. Their blueprint performs authentication before any work.
        if request.blueprint == 'conversion_worker':
            return
        # These two routes use a single-use, ten-minute pairing bearer issued
        # from an authenticated, CSRF-protected user session. No cookies trusted.
        if request.endpoint in ('subtitle_auth_prepare', 'subtitle_auth_complete'):
            return
        if request.method == 'POST':
            expected = session.get('csrf','')
            actual = request.headers.get('X-CSRF-Token') or request.form.get('csrf','')
            if not expected or not secrets.compare_digest(expected, actual):
                return jsonify(error='Genindlæs siden og prøv igen.'),403
        if request.endpoint in ('bot_seeding', 'bot_upload', 'bot_storage'):
            supplied = request.headers.get('X-Hub-Key', '')
            if not hub.enabled or not hub.key or not secrets.compare_digest(hub.key, supplied):
                return jsonify(ok=False, error='Ugyldig appnøgle.'), 403
            return
        # Userscripts refetches this public source from its extension popup.
        # It contains only reviewed code and this server's nonsecret origin.
        if request.endpoint == 'safari_userscript' and request.method in ('GET', 'HEAD'):
            return
        if request.endpoint in ('login','hub_login','static','health','logout'):
            return
        if session.get('authenticated') and hub.enabled:
            try:
                member = hub.current(session.get('hub_uid'), force=request.path == '/api/auth/access' and request.args.get('fresh') == '1')
            except HubError as exc:
                if exc.status != 503:
                    session.clear()
                    session['hub_access_revoked'] = True
                return jsonify(error=str(exc), error_code='access_revoked' if exc.status != 503 else 'hub_unavailable'), exc.status
            if member.get('email_required') and request.endpoint != 'hub_email_update':
                from hub_email import required_response
                return required_response()
        if not session.get('authenticated'):
            if request.path.startswith('/api/'):
                return jsonify(error='Log ind for at fortsætte.', authenticated=False),401
            return redirect('/login')

    @app.after_request
    def headers(response):
        response.headers.update({'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
            'X-Frame-Options':'DENY','Referrer-Policy':'same-origin',
            'Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"})
        if request.endpoint=='cover' and response.status_code==200:
            response.headers['Cache-Control']='private, max-age=3600'
        return response

    @app.errorhandler(413)
    def too_large(_):
        return jsonify(error='Torrentfilen er for stor. Maksimum er 4 MB.'),413

    def authenticate(user=None):
        session.clear()
        session.update(authenticated=True, csrf=secrets.token_urlsafe(32))
        if user:
            session['hub_uid'] = user['id']
        session.permanent = True
        return redirect('/')

    @app.route('/login',methods=['GET','POST'])
    def login():
        session.setdefault('csrf', secrets.token_urlsafe(32))
        error = ''
        if request.method == 'POST':
            with auth_lock:
                address = request.remote_addr
                recent = [t for t in failures.get(address,[]) if time.time()-t < 300]
                failures[address] = recent
                if len(recent) >= 5:
                    return render_template('login.html', error='Vent fem minutter før næste forsøg.', managed=hub.enabled),429
                try:
                    if hub.enabled:
                        user = hub.authenticate(request.form.get('username',''), request.form.get('password',''), request.form.get('first_login_email',''), request.form.get('first_login_password',''), request.form.get('first_login_password_confirm',''))
                        if user.get('email_required') or user.get('must_change_password'):
                            return render_template('login.html', managed=True, email_required=user.get("email_required"), password_required=user.get("must_change_password"), error=user.get('email_error') or 'Første login: Udfyld oplysningerne og vælg din egen adgangskode.')
                    else:
                        auth = json.loads(auth_path.read_text())
                        if request.form.get('username') != 'admin' or not check_password_hash(auth['password_hash'], request.form.get('password','')):
                            raise ValueError('Forkert brugernavn eller adgangskode.')
                        user = None
                    failures.pop(address, None)
                    return authenticate(user)
                except (HubError, ValueError) as exc:
                    recent.append(time.time())
                    error = str(exc)
        return render_template('login.html', error=error, managed=hub.enabled)

    @app.get('/hub-login')
    def hub_login():
        if not hub.enabled:
            return redirect('/login')
        try:
            return authenticate(hub.sso(request.args.get('token','')))
        except HubError as exc:
            session.setdefault('csrf',secrets.token_urlsafe(32))
            return render_template('login.html',error=str(exc),managed=True),exc.status

    @app.post('/logout')
    def logout():
        session.clear()
        return redirect('/login')

    @app.get('/healthz')
    def health():
        return {'ok':True}

    @app.get('/api/auth/access')
    def access():
        return {'ok':True,'authenticated':True}

    @app.post('/api/auth/email')
    def hub_email_update():
        from hub_email import submit_email
        if not hub.enabled:
            return jsonify(ok=False, error='Kræver FjordHub-login.'), 403
        try:
            member = hub.current(session.get('hub_uid'), force=True)
            response = submit_email(member, hub.call)
            hub.expires = 0
            return response
        except HubError as exc:
            return jsonify(ok=False, error=str(exc)), exc.status

    @app.get('/')
    def index():
        return render_template('index.html',csrf=session['csrf'],tracker_providers=PROVIDERS,
                               appearance=state.appearance())

    @app.get('/browser/fjordseed.user.js')
    def safari_userscript():
        try:
            if len(request.args.getlist('origin')) > 1:
                raise ValueError('Angiv kun én FjordSeed-adresse.')
            origin = validate_seed_origin(request.args.get('origin'), request.host, request.scheme)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        try:
            source = build_userscript(origin)
        except (OSError, RuntimeError):
            app.logger.exception('Safari userscript source could not be assembled')
            return jsonify(error='Safari-opsætningen mangler filer. Opdatér FjordSeed og prøv igen.'), 503
        response = app.response_class(source, mimetype='text/plain')
        response.headers['Content-Disposition'] = 'inline; filename="fjordseed.user.js"'
        return response

    @app.get('/api/status')
    def status():
        with state.lock:
            result = runtime.status()
        feeds=rss.entries()
        for torrent in result.get('torrents',[]):
            tags={tag.strip() for tag in str(torrent.get('tags','')).split(',')}
            torrent['rss_feed']=next((e['name'] for e in feeds if 'FjordSeed-RSS-'+e['id'] in tags),
                'RSS-feed (fjernet)' if any(tag.startswith('FjordSeed-RSS-') for tag in tags) else None)
            hashes=[torrent.get(k) for k in ('hash','infohash_v1','infohash_v2')]
            torrent['benefits']=trackers.benefits.snapshot({'hashes':hashes,'name':torrent.get('name','')})
            torrent['cover']=next((url for m in torrent['benefits'].get('matches',[])
                                  if (url:=covers.request(m.get('poster')))),None)
        return jsonify(result)

    @app.get('/api/hub/bot/storage')
    def bot_storage():
        try:
            result = temporary_snapshot()
            return jsonify(ok=True, **{key: result[key] for key in
                           ('temporary_bytes', 'rss_temporary_bytes')})
        except Exception:
            app.logger.exception('Bot storage measurement failed')
            return jsonify(ok=False, error='Midlertidigt pladsforbrug kunne ikke måles.'), 503

    @app.get('/api/hub/bot/upload')
    def bot_upload():
        from bot_upload import upload_choices
        return jsonify(upload_choices(rss, trackers))

    @app.get('/api/hub/bot/seeding')
    def bot_seeding():
        # A separate read-only projection: no session, paths, tracker URLs or keys.
        with state.lock:
            result = runtime.status()
        if not result.get('torrents_available'):
            return jsonify(ok=False, error='FjordSeed kan ikke hente torrentstatus lige nu.'), 503
        fields = ('name', 'state', 'progress', 'upspeed', 'ratio',
                  'ratio_limit', 'ratio_only', 'seeding_time', 'seeding_time_limit',
                  'seeding_unlimited', 'seeding_goal_reached', 'waiting_for_downloaders')
        rows = result.get('torrents', [])
        activity = request.args.get('activity', 'all')
        if activity not in {'all', 'seeding', 'downloading'}:
            return jsonify(ok=False, error='Ugyldig aktivitet'), 400
        if activity == 'seeding':
            rows = [row for row in rows if row.get('state') in {'uploading', 'forcedUP'}
                    and type(row.get('upspeed')) in (int, float)
                    and math.isfinite(row['upspeed']) and row['upspeed'] > 0]
        elif activity == 'downloading':
            rows = [row for row in rows if row.get('state') in
                    {'downloading', 'forcedDL', 'stalledDL', 'metaDL', 'forcedMetaDL'}
                    and isinstance(row.get('progress'), (int, float)) and row['progress'] < 1]
        return jsonify(ok=True, total=len(rows), more=len(rows) > 500,
                       torrents=[{k: row[k] for k in fields if k in row} for row in rows[:500]])

    @app.get('/api/covers/<ident>')
    def cover(ident):
        path=covers.path(ident)
        if path is None:
            return '',404
        try:
            with path.open('rb') as image:
                signature=image.read(12)
            mimetype='image/jpeg' if signature.startswith(b'\xff\xd8\xff') else 'image/png' if signature.startswith(b'\x89PNG') else 'image/webp'
            return send_file(path,mimetype=mimetype,conditional=True)
        except FileNotFoundError:
            return '',404

    @app.post('/api/torrents/preview')
    def preview_torrent():
        magnet = request.form.get('magnet','').strip()
        uploaded = request.files.get('torrent')
        if bool(magnet) == bool(uploaded):
            return jsonify(error='Vælg enten et magnetlink eller en torrentfil.'),400
        try:
            if uploaded and not uploaded.filename.lower().endswith('.torrent'):
                raise ValueError('Vælg en .torrent-fil.')
            meta = magnet_meta(magnet) if magnet else torrent_meta(uploaded.read(4*1024*1024+1))
            selected=request.form.get('tracker_id','')
            result=trackers.benefits.request(meta,selected)
            accounts={a['id']:a for a in trackers.public()['trackers']}
            matches=result.get('matches',[])
            if not matches and selected in accounts and result.get('status')!='pending':
                matches=[{'tracker_id':selected,'tracker_name':accounts[selected]['name'],'freeleech':None}]
            estimates=[ratio_estimate(m,accounts.get(m.get('tracker_id')),
                meta.get('size') if meta.get('size') is not None else m.get('size')) for m in matches]
            from covers import poster_url
            poster = next((m.get('poster') for m in result.get('matches', []) if poster_url(m.get('poster'))), None)
            cover = covers.request(poster)
            title = next((m['title'] for m in result.get('matches', [])
                          if isinstance(m.get('title'), str) and m['title'].strip()), meta.get('name', ''))
            return jsonify({**result, 'ratio_estimates': estimates,
                            'torrent': {'title': title[:500], 'cover': cover,
                                        'cover_pending': bool(poster and not cover)}})
        except ValueError as exc:
            return jsonify(error=str(exc)),400

    @app.route('/api/appearance', methods=['GET', 'POST'])
    def appearance_settings():
        if request.method == 'GET':
            return jsonify(state.appearance())
        try:
            return jsonify(state.save_appearance(request.get_json(silent=True)))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @app.post('/api/settings')
    def settings():
        try:
            with state.lock:
                runtime.configure(request.get_json(silent=True))
            return {'ok':True}
        except ValueError as exc:
            return jsonify(error=str(exc)),400
        except Exception:
            return jsonify(error='FjordVPN kunne ikke kontaktes. Opdatér og start FjordVPN.'),503

    @app.route('/api/streaming',methods=['GET','POST'])
    @app.route('/api/streaming/flix',methods=['GET'])
    @app.route('/api/streaming/connect',methods=['POST'])
    def streaming_settings():
        try:
            if hub.enabled and hub.current(session.get('hub_uid'),force=True).get('hub_role')!='admin':
                return jsonify(error='Streaming og fælles mapper kræver en FjordHub-administrator.'),403
            streaming=Streaming(runtime)
            if request.path.endswith('/flix'):
                return jsonify(ok=True,**streaming.candidates())
            if request.method=='GET':return jsonify(ok=True,**streaming.public())
            data=request.get_json(silent=True)
            if not isinstance(data,dict):raise ValueError('Ugyldige streamingindstillinger.')
            if request.path.endswith('/connect'):
                return jsonify(ok=True,**streaming.connect(data.get('library_id')))
            return jsonify(ok=True,**streaming.save(data.get('enabled'),buffer_enabled=data.get('buffer_enabled'),move_retained=data.get('move_retained'),conversion_enabled=data.get('conversion_enabled'),conversion_bitrate=data.get('conversion_bitrate')))
        except HubError as exc:
            return jsonify(error=str(exc)),exc.status
        except ValueError as exc:
            return jsonify(error=str(exc)),400
        except Exception:
            app.logger.exception('Streaming operation failed')
            return jsonify(error='Streaming kunne ikke indstilles. Kontrollér FjordFlix og lageradgangen.'),503

    temporary_cache={}
    temporary_lock=threading.Lock()

    def temporary_snapshot():
        storage = Storage(runtime)
        paths = tuple(dict.fromkeys([str(runtime.host_downloads), storage.public()['path']] +
                                    [p['path'] for p in storage.settings()['locations']]))
        with temporary_lock:
            selected = storage.public()['path']
            if (temporary_cache.get('paths') != paths or temporary_cache.get('selected') != selected
                    or time.monotonic() - temporary_cache.get('at', 0) >= 30):
                result = storage.temporary_usage(paths)
                from storage_release import schedule
                result['release_schedule']=schedule(result.pop('_release_sources',[]),runtime)
                temporary_cache.update(paths=paths, selected=selected, at=time.monotonic(), result=result)
            return dict(temporary_cache['result'])

    @app.route('/api/storage', methods=['GET','POST'])
    @app.get('/api/storage/usage')
    @app.get('/api/storage/temporary-usage')
    @app.post('/api/storage/mount-plan')
    @app.post('/api/storage/folders')
    def storage_settings():
        try:
            if hub.enabled and hub.current(session.get('hub_uid'), force=True).get('hub_role') != 'admin':
                return jsonify(error='Valg af servermapper kræver en FjordHub-administrator.'),403
            storage = Storage(runtime)
            if request.path.endswith('/mount-plan'):
                if not hub.enabled:raise ValueError('Proxmox-tilslutning kræver FjordHub.')
                data=request.get_json(silent=True) or {}
                inventory=hub.call('/api/hub/apps/fjordseed/library',{'user_id':session.get('hub_uid')},method='GET',timeout=55)
                from storage_mount import mount_plan
                return jsonify(ok=True,**mount_plan(inventory,data.get('storage_id'),runtime.uid,runtime.gid))
            if request.path.endswith('/folders'):
                data=request.get_json(silent=True) or {}
                return jsonify(ok=True,**storage.create_folder(data.get('parent'),data.get('name')))
            if request.path.endswith('/temporary-usage'):
                return jsonify(ok=True, path=storage.public()['path'], **temporary_snapshot())
            if request.path.endswith('/usage'):
                current = storage.public()
                usage = storage.helper('usage',source=current['path'])
                return jsonify(ok=True,path=current['path'],**usage)
            if request.method == 'POST':
                data = request.get_json(silent=True)
                if not isinstance(data,dict):
                    raise ValueError('Vælg en mappe.')
                with runtime.state.lock:
                    return jsonify(ok=True, **storage.select(data.get('path')))
            if request.args.get('browse') == '1':
                return jsonify(storage.helper('browse',request.args.get('path','')))
            if request.args.get('proxmox') == '1':
                if not hub.enabled:
                    raise ValueError('Proxmox-oversigten kræver en forbindelse til FjordHub.')
                try:
                    inventory = hub.call('/api/hub/apps/fjordseed/library',
                        {'user_id':session.get('hub_uid')},method='GET',timeout=55)
                except HubError as exc:
                    # The user's session was checked above. This rejection belongs
                    # to the app-to-app storage request, not the browser login.
                    # Older Hub versions reject the unknown route with HTTP 401.
                    if exc.status == 401:
                        return jsonify(error='FjordHub afviste lageroversigten. Opdatér FjordHub til nyeste version. '
                            'Hvis fejlen fortsætter, skal FjordSeeds forbindelse til FjordHub kontrolleres.',
                            error_code='storage_integration_unavailable'),503
                    raise
                return jsonify(inventory)
            return jsonify(storage.public())
        except HubError as exc:
            return jsonify(error=str(exc)),exc.status
        except ValueError as exc:
            return jsonify(error=str(exc)),400
        except Exception:
            app.logger.exception('Storage operation failed')
            return jsonify(error='Lageret kunne ikke åbnes. Kontrollér Docker og skriverettigheder.'),503

    @app.get('/api/trackers')
    def tracker_status():
        return jsonify(trackers.public())

    @app.get('/api/trackers/<ident>/history')
    def tracker_chart_history(ident):
        try:
            days=int(request.args.get('days','7'))
            if days not in (1,7,30):raise ValueError
        except (TypeError,ValueError):
            return jsonify(error='Vælg 24 timer, 7 dage eller 30 dage.'),400
        with trackers.lock:
            if not any(entry['id']==ident for entry in trackers.entries()):
                return jsonify(error='Trackeren findes ikke længere.'),404
            try:
                if request.args.get('mode')=='changes':
                    return jsonify(account=trackers.history.changes(ident),seedbox=trackers.history.changes('seedbox'),interval=HISTORY_INTERVAL)
                return jsonify(account=trackers.history.samples(ident,days),
                               seedbox=trackers.history.samples('seedbox',days),days=days,interval=HISTORY_INTERVAL)
            except Exception:
                app.logger.exception('Chart history could not be read')
                return jsonify(error='Historikken kunne ikke hentes. Prøv igen senere.'),503

    @app.get('/api/rss')
    def rss_status():
        result=rss.public()
        from rss_budget import public as budget_public
        budget=budget_public(state.root, rss.storage_limit())
        result['storage_budget']=budget
        for feed in result['feeds']:
            feed['download_status']=rss_gate.reports.get(feed['id'],'Afventer feedposter.')
            if feed['enabled'] and budget.get('near_limit') and feed['id'] in rss_gate.storage_paused:
                feed['status']='storage_paused'
            if feed['enabled'] and budget.get('reason') in ('pending','measurement_error'):
                feed['status']='pending'
                from rss_gate import budget_message
                feed['download_status']=budget_message(budget)
        return jsonify({**result,'download_path':Storage(runtime).public()['path'] if hasattr(runtime,'host_downloads') else '/downloads'})

    @app.post('/api/rss/storage-limit')
    def rss_storage_limit():
        try:
            with state.lock, rss.lock:
                config=rss.save_storage_limit(request.get_json(silent=True))
                if not testing:
                    write_snapshot(state.root,runtime.uid,runtime.gid)
            return jsonify(ok=True, **config)
        except ValueError as exc:
            return jsonify(error=str(exc)),400

    @app.get('/api/rss/<ident>/history')
    def rss_download_history(ident):
        try:
            return jsonify(downloads=rss.download_history(ident))
        except (OSError, json.JSONDecodeError):
            return jsonify(error='Historikken kunne ikke læses. Prøv igen.'),503
        except ValueError as exc:
            return jsonify(error=str(exc)),404

    @app.get('/api/rss/<ident>/history/groups')
    def rss_history_groups(ident):
        from rss_history import grouped
        try:
            with rss.lock:
                items=rss.download_history(ident)
                feed=next(e for e in rss.entries() if e['id']==ident)
            return jsonify(groups=grouped(items,feed.get('title_exclude',[])),count=len(items))
        except (OSError,json.JSONDecodeError):
            return jsonify(error='Historikken kunne ikke læses. Prøv igen.'),503
        except ValueError as exc:
            return jsonify(error=str(exc)),404

    @app.post('/api/rss/<ident>/history/covers')
    def rss_history_covers(ident):
        from rss_history import grouped, group_cover
        data = request.get_json(silent=True)
        keys = data.get('groups') if isinstance(data, dict) else None
        if (not isinstance(keys, list) or not 1 <= len(keys) <= 40
                or any(not isinstance(key, str) or not key or len(key) > 1000 for key in keys)):
            return jsonify(error='Vælg mellem 1 og 40 grupper.'), 400
        try:
            groups = grouped(rss.download_history(ident))
            wanted = set(keys)
            return jsonify(covers={group['key']: group_cover(group, trackers.benefits, covers)
                                   for group in groups if group['key'] in wanted})
        except (OSError, json.JSONDecodeError):
            return jsonify(error='Historikken kunne ikke læses. Prøv igen.'), 503
        except ValueError as exc:
            return jsonify(error=str(exc)), 404

    @app.post('/api/rss/<ident>/history/exclude')
    def rss_history_exclude(ident):
        from rss_history import grouped
        from rss import title_key
        data=request.get_json(silent=True)
        if not isinstance(data,dict) or not isinstance(data.get('group'),str):
            return jsonify(error='Vælg en serie fra historikken.'),400
        excluded=data.get('excluded',True)
        if type(excluded) is not bool:
            return jsonify(error='Vælg om titlen skal udelukkes eller tillades.'),400
        with state.lock,rss.lock:
            try:
                feed=next((e for e in rss.entries() if e['id']==ident),None)
                if not feed:raise ValueError('Feedet findes ikke længere.')
                group=next((g for g in grouped(rss.download_history(ident),feed.get('title_exclude',[])) if g['key']==data['group']),None)
                if not group:raise ValueError('Serien findes ikke i feedets historik.')
                if group['excluded']==excluded:return jsonify(ok=True,excluded=excluded)
                titles=feed.get('title_exclude',[])
                titles=[*titles,group['exclude_title']] if excluded else [title for title in titles if title_key(title)!=group['key']]
                result=save_rss_data({'id':ident,'title_exclude':titles})
                return result
            except (OSError,json.JSONDecodeError):
                return jsonify(error='Historikken kunne ikke læses. Prøv igen.'),503
            except ValueError as exc:
                return jsonify(error=str(exc)),400

    @app.post('/api/rss/<ident>/history/sources')
    def rss_history_sources(ident):
        data=request.get_json(silent=True)
        if not isinstance(data,dict) or not isinstance(data.get('sources'),list):
            return jsonify(error='Vælg feeds til historikken.'),400
        # History links have no effect on download rules or the VPN worker.
        try:
            with state.lock,rss.lock:
                current=next((e for e in rss.entries() if e['id']==ident),None)
                if not current:raise ValueError('Feedet findes ikke længere.')
                rss.save({**current,'history_sources':data['sources']})
            return jsonify(ok=True)
        except ValueError as exc:
            return jsonify(error=str(exc)),400

    @app.post('/api/rss')
    def save_rss():
        return save_rss_data(request.get_json(silent=True))

    @app.post('/api/rss/<ident>/enabled')
    def set_rss_enabled(ident):
        data=request.get_json(silent=True)
        if not isinstance(data,dict) or type(data.get('enabled')) is not bool:
            return jsonify(error='Vælg tændt eller slukket for feedet.'),400
        return save_rss_data({'id':ident,'enabled':data['enabled']})

    def save_rss_data(data):
        try:
            with state.lock,rss.lock:
                current=next((e for e in rss.entries() if isinstance(data,dict) and e['id']==data.get('id')),None)
                if isinstance(data,dict) and data.get('id') and not current:
                    raise ValueError('Feedet findes ikke længere.')
                merged={**(current or {}),**data} if isinstance(data,dict) else data
                if isinstance(merged,dict) and not merged.get('url'):
                    merged['url']=(current or {}).get('url','')
                validated=validate_feed(merged)
                if data.get('require_folder') is True and not validated['folder']:
                    raise ValueError('Vælg en mappe til feedets downloads.')
                if (data.get('require_retained_folder') is True and not validated['convert']
                        and validated['ratio_action'] in ('keep','stop_keep') and not validated['folder']):
                    raise ValueError('Vælg en mappe i Behold.')
                if validated['convert'] and not (current or {}).get('convert') and not state.get().get('streaming',{}).get('conversion_enabled',False):
                    raise ValueError('Slå GPU-konvertering til under Streaming først.')
                retained_pause=(current and not validated['enabled']
                    and validated['required_badges']==current.get('required_badges',[])
                    and validated['tracker_id']==current.get('tracker_id',''))
                if validated['required_badges'] and not retained_pause:
                    from urllib.parse import urlsplit
                    with trackers.lock:
                        tracker=next((e for e in trackers.entries() if e['id']==validated['tracker_id']),None)
                        provider=PROVIDERS.get(tracker['provider']) if tracker else None
                        if not provider:
                            raise ValueError('Vælg en understøttet tracker til badgekontrol.')
                        if urlsplit(validated['url']).hostname not in provider['hosts']:
                            raise ValueError('RSS-feedet skal høre til den valgte tracker.')
                        if validated['enabled'] and not trackers.badge_ready(tracker['id']):
                            raise ValueError('Trackerens API-adgang skal være aktiv, før feedet kan startes med badgekrav.')
                if (data.get('create_retained_folder') is True and not validated['convert']
                        and validated['ratio_action'] in ('keep','stop_keep')):
                    runtime.rpc('library-create-retained-folder', {'name':validated['folder'],'plex_library':data.get('plex_library','')})
                ident=rss.save(merged, explicit_start=bool(data.get('download_from')))
                sync_feed_changes()
                return {'ok':True,'id':ident}
        except ValueError as exc:
            return jsonify(error=str(exc)),400

    @app.post('/api/rss/<ident>/delete')
    def remove_rss(ident):
        try:
            with state.lock,rss.lock:
                rss.remove(ident)
                sync_feed_changes()
            return {'ok':True}
        except ValueError as exc:
            return jsonify(error=str(exc)),400

    def sync_feed_changes():
        if testing:
            return
        write_snapshot(state.root,runtime.uid,runtime.gid)
        if state.get()['enabled']:
            try:
                runtime.rpc('rss_sync',{})
            except Exception:
                # Never leave an older, less restrictive native rule running.
                runtime.stop()

    @app.post('/api/trackers')
    def save_tracker():
        try:
            ident = trackers.save(request.get_json(silent=True))
            trackers.benefits.publish_green()
            return {'ok':True,'id':ident}
        except ValueError as exc:
            return jsonify(error=str(exc)),400

    @app.post('/api/trackers/<ident>/delete')
    def delete_tracker(ident):
        try:
            trackers.remove(ident)
            trackers.benefits.publish_green()
            return {'ok':True}
        except ValueError as exc:
            return jsonify(error=str(exc)),400

    def package_owner():
        return 'hub:' + str(session['hub_uid']) if 'hub_uid' in session else 'local'

    @app.route('/api/manual-package', methods=['GET', 'POST'])
    def package_draft():
        if request.method == 'GET':
            return jsonify(manual_package.public(package_owner()))
        uploaded = request.files.get('torrent')
        if not uploaded or request.form.get('rss') or request.form.get('url'):
            return jsonify(error='Vælg en torrentfil til manuel download. RSS kan ikke lægges i pakken.'), 400
        try:
            return jsonify(manual_package.add(package_owner(), uploaded.read(4*1024*1024+1), uploaded.filename))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @app.get('/api/manual-package/<ident>/file')
    def package_file(ident):
        try:
            item = manual_package.get(package_owner(), ident)
            if item is None:
                return jsonify(error='Filen ligger ikke længere i pakken.'), 404
            return send_file(io.BytesIO(base64.b64decode(item['base64'])), mimetype='application/x-bittorrent',
                             as_attachment=True, download_name=item['name'])
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @app.post('/api/manual-package/remove')
    def package_remove():
        data = request.get_json(silent=True)
        try:
            return jsonify(manual_package.remove(package_owner(), data.get('ids') if isinstance(data, dict) else None))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @app.post('/api/torrents')
    def add():
        ident = request.form.get('package_item_id')
        if ident is None:
            return add_request()
        if request.form.get('magnet') or request.files:
            return jsonify(error='Et pakkeelement kan ikke kombineres med andre kilder.'), 400
        with state.lock:
            try:
                item = manual_package.get(package_owner(), ident)
            except ValueError as exc:
                return jsonify(error=str(exc)), 400
            if item is None:
                if ident in manual_package.read(package_owner()).get('completed', []):
                    return jsonify(ok=True, already_added=True)
                return jsonify(error='Filen ligger ikke længere i pakken. Genindlæs pakken.'), 404
            response = add_request(FileStorage(io.BytesIO(base64.b64decode(item['base64'])), filename=item['name']))
            response = app.make_response(response)
            if response.status_code < 300:
                manual_package.remove(package_owner(), [ident], completed=True)
            return response

    def add_request(staged=None):
        try:
            convert=request.form.get('convert','false')
            if convert not in ('true','false'):
                raise ValueError('Ugyldigt konverteringsvalg.')
            convert=convert=='true'
            if convert and not Streaming(runtime).public()['conversion_enabled']:
                raise ValueError('Slå GPU-konvertering til under Streaming først.')
            policy = share_policy({'ratio_limit':1,'ratio_action':'delete'} if convert else request.form, manual=True)
            if ('retained' in request.form and policy['ratio_action'] in ('keep','stop_keep')
                    and not request.form['retained'].strip()):
                raise ValueError('Vælg en mappe i Behold.')
        except ValueError as exc:
            return jsonify(error=str(exc)),400
        magnet = request.form.get('magnet','').strip()
        uploaded = staged if staged is not None else request.files.get('torrent')
        if bool(magnet) == bool(uploaded):
            return jsonify(error='Vælg enten et magnetlink eller en torrentfil.'),400
        if magnet:
            if len(magnet) > 16384 or not magnet.startswith('magnet:?') or '\n' in magnet or '\r' in magnet:
                return jsonify(error='Indtast et gyldigt magnetlink.'),400
            payload = {'magnet':magnet}
        else:
            if not uploaded.filename.lower().endswith('.torrent'):
                return jsonify(error='Vælg en .torrent-fil.'),400
            raw = uploaded.read(4*1024*1024)
            if not raw or raw[:1] != b'd':
                return jsonify(error='Torrentfilen er ugyldig.'),400
            payload = {'torrent':base64.b64encode(raw).decode()}
        response=app.make_response(invoke('add', {**payload, **policy,'convert':convert, **({'retained':request.form['retained'],'plex_library':request.form.get('plex_library','')} if request.form.get('retained') and policy['ratio_action'] in ('keep','stop_keep') else {})}))
        if response.status_code<300:
            try:
                meta=magnet_meta(magnet) if magnet else torrent_meta(raw)
                trackers.benefits.snapshot(meta)
            except ValueError:
                # Magnet metadata can become available after the client starts.
                pass
        return response

    @app.get('/api/retained-folders')
    def retained_folders():
        return invoke('library-retained-folders', {})

    @app.post('/api/torrents/<ident>/refresh-metadata')
    def refresh_torrent_metadata(ident):
        if not re.fullmatch('[a-fA-F0-9]{40}|[a-fA-F0-9]{64}',ident):
            return jsonify(error='Ugyldig torrent.'),400
        with state.lock:
            result=runtime.status()
        if result.get('torrents_available') is False:
            return jsonify(error='Torrentstatus er ikke tilgængelig lige nu.'),503
        torrent=next((t for t in result.get('torrents',[]) if ident.lower() in
                      [str(t.get(k,'')).lower() for k in ('hash','infohash_v1','infohash_v2')]),None)
        if torrent is None:
            return jsonify(error='Torrenten findes ikke.'),404
        if not str(torrent.get('name','')).strip():
            return jsonify(error='Afventer torrentens navn og metadata.'),409
        meta={'hashes':[torrent.get(k) for k in ('hash','infohash_v1','infohash_v2')],
              'name':torrent['name']}
        return jsonify(ok=True,benefits=trackers.benefits.refresh_snapshot(meta))

    @app.post('/api/torrents/<ident>/<action>')
    def torrent_action(ident, action):
        if action not in ('start','stop','delete','delete-files','partial-preview','partial-approve','ratio','conversion-retry','move-to-seeder','sort-retained') or not re.fullmatch('[a-fA-F0-9]{40}|[a-fA-F0-9]{64}',ident):
            return jsonify(error='Ugyldig handling.'),400
        payload=request.get_json(silent=True)
        if payload is None:
            payload={}
        if not isinstance(payload,dict) or type(payload.get('confirm_early_stop',False)) is not bool:
            return jsonify(error='Ugyldig bekræftelse.'),400
        if action in ('partial-preview','partial-approve'):
            data={'hash':ident.lower()}
            if action=='partial-approve':
                token=payload.get('token')
                if payload.get('confirm') is not True or not isinstance(token,str) or not re.fullmatch('[a-f0-9]{64}',token):
                    return jsonify(error='Gennemgå og godkend fillisten først.'),400
                data.update(token=token,confirm=True)
            return invoke('library-'+action,data)
        if action=='sort-retained':
            return invoke('library-sort-retained', {'hash':ident.lower(), 'retained':payload.get('retained',''),'plex_library':payload.get('plex_library','')})
        if action=='move-to-seeder':
            move={'hash':ident.lower()}
            if 'ratio_action' in payload:
                try:
                    policy=share_policy(payload, manual=True)
                    if policy['ratio_limit']<1: raise ValueError('Målratio skal være mindst 1.')
                    policy['extra_seed_hours']=extra_seed_hours(payload.get('extra_seed_hours',0))
                except ValueError as exc:
                    return jsonify(error=str(exc)),400
                move['policy']=policy
            return invoke('library-move-to-seeder', move)
        if action=='ratio':
            try:
                policy=share_policy({key:payload[key] for key in ('ratio_limit','ratio_action','seed_minutes') if key in payload}, manual=True)
                if policy['ratio_limit']<1:
                    raise ValueError('Stop-ratio skal være mindst 1.')
                extra=extra_seed_hours(payload['extra_seed_hours']) if 'extra_seed_hours' in payload else None
            except ValueError as exc:
                return jsonify(error=str(exc)),400
            data={'hash':ident,'ratio_limit':policy['ratio_limit']}
            if extra is not None:
                data['extra_seed_hours']=extra
            if 'ratio_action' in payload:
                data['ratio_action']=policy['ratio_action']
                if 'seed_minutes' in policy:
                    data['seed_minutes']=policy['seed_minutes']
            if payload.get('in_seeder') is True: data['in_seeder']=True
            if payload.get('saved_original') is True: data['saved_original']=True
            return invoke(action,data)
        data={'hash':ident,'confirm_early_stop':payload.get('confirm_early_stop',False)}
        if payload.get('saved_original') is True: data['saved_original']=True
        if action=='delete':
            if type(payload.get('delete_files',False)) is not bool:
                return jsonify(error='Vælg om downloadede filer skal slettes.'),400
            data['delete_files']=payload.get('delete_files',False)
        return invoke(action, data)

    def invoke(action, data):
        try:
            with state.lock:
                if not state.get()['enabled']:
                    raise ValueError('Start seedboxen med en aktiv VPN først.')
                return jsonify(runtime.rpc(action, data))
        except ValueError as exc:
            return jsonify(error=str(exc)),409
        except Exception:
            return jsonify(error='qBittorrent er ikke tilgængelig. Kontrollér VPN-status.'),503

    def worker():
        checked=0
        history_checked=None
        while not stop.is_set():
            runtime.sync_conversion()
            try:
                manager=app.extensions.get('remote_conversion')
                if manager:manager.tick()
                if state.get().get('enabled'): runtime.rpc('library-workflow-tick', {})
            except Exception:
                app.logger.exception('Conversion queue check failed; durable jobs remain queued.')
            if time.monotonic()-checked>10:
                try:
                    # Dates for RSS downloads must be discovered with no open UI.
                    with state.lock:
                        result=runtime.status()
                    if result.get('torrents_available'):
                        notifier.observe_seed(result.get('torrents', []), rss.entries())
                        if history_checked is None or time.monotonic()-history_checked>=HISTORY_INTERVAL:
                            try:
                                with state.lock:
                                    traffic=runtime.rpc('traffic_history',{})
                                trackers.history.record('seedbox',traffic)
                                history_checked=time.monotonic()
                            except Exception:
                                app.logger.exception('Physical traffic chart sample failed')
                                # Retry after a minute, not on every status check.
                                history_checked=time.monotonic()-HISTORY_INTERVAL+60
                    for row in result.get('torrents',[]):
                        meta={'hashes':[row.get(k) for k in ('hash','infohash_v1','infohash_v2')],'name':row.get('name','')}
                        trackers.benefits.snapshot(meta)
                        if 'FjordSeed-RSS-' in str(row.get('tags','')):
                            trackers.benefits.accounting_poll(meta)
                except Exception:
                    pass
                checked=time.monotonic()
            stop.wait(3)

    if not testing:
        threading.Thread(target=runtime.run, args=(stop,), name='vpn-reconcile', daemon=True).start()
        threading.Thread(target=worker, name='seed-maintenance', daemon=True).start()
        threading.Thread(target=notifier.run, args=(stop,), daemon=True).start()
        threading.Thread(target=trackers.run, args=(stop,), daemon=True).start()
        threading.Thread(target=trackers.benefits.run, args=(stop,), daemon=True).start()
        threading.Thread(target=covers.run, args=(stop,), daemon=True).start()
        threading.Thread(target=rss_gate.run, args=(stop,), daemon=True).start()
    from remote_conversion import register as register_remote_conversion
    register_remote_conversion(app,state,runtime)
    from subtitle_translation import register as register_subtitles
    register_subtitles(app,state,runtime,stop,testing)
    from merge_routes import register as register_merge
    register_merge(app,runtime,stop,testing)
    return app


if __name__ == '__main__':
    from waitress import serve
    application = create_app()
    def shutdown(*_):
        application.extensions['stop'].set()
        with application.extensions['state'].lock:
            application.extensions['runtime'].stop()
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    serve(application, host='0.0.0.0', port=8088, threads=8)
