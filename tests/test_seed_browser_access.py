from unittest.mock import Mock

from app import create_app
from test_app import FakeRuntime, login


def test_browser_requires_login_enrollment_admin_and_csrf(tmp_path):
    app = create_app(tmp_path, testing=True, runtime_factory=FakeRuntime)
    assert app.test_client().get('/tracker-browser').status_code == 302
    client, headers = login(app)
    assert client.get('/tracker-browser').status_code == 404
    flag = tmp_path/'qbit/nordic-seed-check.enabled'
    flag.parent.mkdir(exist_ok=True)
    flag.touch()
    assert client.get('/tracker-browser').status_code == 200
    assert client.post('/api/tracker-browser/open').status_code == 403
    assert client.post('/api/tracker-browser/frame',headers=headers).status_code == 403
    hub = app.extensions['hub']
    hub.enabled = True
    hub.current = Mock(return_value={'hub_role':'user'})
    assert client.get('/tracker-browser').status_code == 403
    assert client.post('/api/tracker-browser/open',headers=headers).status_code == 403


def test_save_and_remove_browser_login(tmp_path):
    from nordic_login import credential_path, cipher
    import json
    app = create_app(tmp_path, testing=True, runtime_factory=FakeRuntime)
    runtime = app.extensions["runtime"]
    runtime.client = Mock()
    result = runtime.client.containers.get.return_value.exec_run.return_value
    result.exit_code, result.output = 0, b'confirmed'
    client, headers = login(app)
    (tmp_path/'qbit').mkdir(exist_ok=True)
    (tmp_path/'qbit/nordic-seed-check.enabled').touch()
    form = {'username':'example', 'password':'sample-only'}
    url = '/tracker-browser/login'
    assert client.post(url, data=form).status_code == 403
    assert client.post(url, headers=headers, data=form).status_code == 303
    stored = credential_path(tmp_path).read_bytes()
    assert b'sample-only' not in stored
    assert json.loads(cipher(tmp_path).decrypt(stored)) == ['example', 'sample-only']
    assert b'sample-only' not in client.get('/tracker-browser').data
    assert client.post(url, headers=headers, data={'action':'remove'}).status_code == 303
    assert not credential_path(tmp_path).exists()
