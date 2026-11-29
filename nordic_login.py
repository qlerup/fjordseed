"""Private storage and short-lived transport for the dedicated tracker login."""
import base64
import hashlib
import io
import json
import secrets
import tarfile
import threading

from cryptography.fernet import Fernet
from state import atomic


browser_lock = threading.Lock()


def credential_path(root):
    return root / 'nordic-browser-login.enc'


def cipher(root):
    secret = (root / 'session-secret').read_bytes()
    key = hashlib.sha256(b'nordic-browser-login\0' + secret).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def save(root, username, password):
    content = json.dumps([username, password]).encode()
    atomic(credential_path(root), cipher(root).encrypt(content).decode())


def run_check(browser, command, root):
    path = credential_path(root)
    if not path.exists():
        return browser.exec_run(command)
    data = cipher(root).decrypt(path.read_bytes())
    return run_with_login(browser, command, data)


def run_with_login(browser, command, data):
    name = 'fjordseed-' + secrets.token_hex(20)
    info = tarfile.TarInfo(name)
    info.mode = 0o600
    info.size = len(data)
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode='w') as tar:
        tar.addfile(info, io.BytesIO(data))
    temporary = '/dev/shm/' + name
    try:
        if not browser.put_archive('/dev/shm', archive.getvalue()):
            raise RuntimeError('Temporary login unavailable')
        return browser.exec_run(command + [temporary], user='0')
    finally:
        browser.exec_run(['rm', '-f', temporary], user='0')
