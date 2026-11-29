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
