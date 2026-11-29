from datetime import datetime, timezone
from unittest.mock import Mock

from tracker_warnings import TrackerWarnings


def test_pagination_and_restart_retry(tmp_path):
    hub = Mock(enabled=True)
    warnings = TrackerWarnings(tmp_path, hub)
    entry = {'id': 'account'}
    stamp = datetime.now(timezone.utc).isoformat()
    def notice(ident, kind):
        return dict(id=ident, type=kind, created_at=stamp,
                    body='Hit and run pre-warning on Example.S01E02. Start seeding it.')
    def read(entry, url, params):
        page = params['page']
        rows = [notice('3', 'forum')] if page == 1 else [notice('2', 'user_pre_warning')]
        return {'data': dict(current_page=page, last_page=2, data=rows)}
    warnings.store('account', *warnings.fetch(entry, read))
    assert [row['filename'] for row in warnings.recent('account')] == ['Example.S01E02']
    hub.call.return_value = {'queued': False}
    warnings.deliver()
    first = hub.call.call_args
    restarted = TrackerWarnings(tmp_path, hub)
    assert restarted.fetch(entry, read) == ([], '3')
    hub.call.return_value = {'queued': True}
    restarted.deliver()
    restarted.deliver()
    assert hub.call.call_count == 2 and first == hub.call.call_args
