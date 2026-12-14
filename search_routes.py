"""Authenticated, session-owned search jobs with bounded lifetime."""
import secrets
import threading
import time

from flask import Blueprint, jsonify, request, session


def register(app, state, runtime):
    bp = Blueprint('torrent_search', __name__, url_prefix='/api/search')
    jobs, lock = {}, threading.RLock()
    # Leave web workers free for status, navigation and foreground actions.
    automatic = threading.BoundedSemaphore(5)

    def rpc(action, data):
        with state.lock:
            if not state.get()['enabled']:
                raise ValueError('Start seedboxen med en aktiv VPN først.')
            return runtime.rpc(action, data)

    @bp.errorhandler(ValueError)
    def invalid(exc):
        return jsonify(error=str(exc)), 409

    @bp.errorhandler(Exception)
    def unavailable(exc):
        app.logger.warning('Torrent search unavailable: %s', type(exc).__name__)
        return jsonify(error='Søgning er ikke tilgængelig. Kontrollér VPN og søgemaskiner.'), 503

    def body():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise ValueError('Ugyldig søgeanmodning.')
        return data

    def public(result):
        return {k: v for k, v in result.items() if k != '_search_session'}

    def job_data(job, **extra):
        return {'id': job['id'], **({'_search_session': job['session']} if job.get('session') else {}), **extra}

    @bp.get('/plugins')
    def plugins():
        return jsonify(public(rpc('search-plugins', {})))

    @bp.post('/plugins')
    def install():
        return jsonify(public(rpc('search-install', {'name': body().get('name')})))

    @bp.post('')
    def start():
        data = body()
        owner = session.setdefault('search_owner', secrets.token_hex(16))
        with lock:
            # One job per browser session; old searches must not consume the
            # native five-search limit or leak results to another session.
            for token, job in list(jobs.items()):
                if job['owner'] == owner or time.monotonic() - job['last_active'] > 600:
                    rpc('search-delete', job_data(job))
                    del jobs[token]
            if len(jobs) >= 5:
                raise ValueError('Der er allerede fem søgninger. Prøv igen om lidt.')
            result = rpc('search-start', {'pattern': data.get('pattern'), 'plugin': data.get('plugin', 'enabled')})
            token = secrets.token_hex(16)
            jobs[token] = {'id': result['id'], 'owner': owner, 'last_active': time.monotonic(),
                           'session': result.get('_search_session', {})}
        return jsonify(token=token)

    @bp.post('/<token>/test')
    def test_connection(token):
        from torrent_search import integer
        with lock:
            job = jobs.get(token)
            if not job or job['owner'] != session.get('search_owner'):
                return jsonify(error='Søgningen findes ikke. Start en ny søgning.'), 404
            if time.monotonic() - job['last_active'] > 600:
                raise ValueError('Søgningen er udløbet. Søg igen.')
            data = body()
            params = job_data(job, offset=integer(data.get('offset')))
            background = data.get('automatic') is True
            if background:
                # A long result list may take more than ten minutes to scan.
                job['last_active'] = time.monotonic()
        # Polling, other searches and VPN supervision must continue during the probe.
        with state.lock:
            if not state.get()['enabled']:
                raise ValueError('Start seedboxen med en aktiv VPN først.')
        if not background:
            return jsonify(public(runtime.rpc('search-test', params)))
        if not automatic.acquire(blocking=False):
            return jsonify(status='busy')
        try:
            return jsonify(public(runtime.rpc('search-test', params)))
        finally:
            automatic.release()

    @bp.route('/<token>', methods=['GET', 'POST'])
    def job_action(token):
        with lock:
            job = jobs.get(token)
            if not job or job['owner'] != session.get('search_owner'):
                return jsonify(error='Søgningen findes ikke. Start en ny søgning.'), 404
            data = body() if request.method == 'POST' else {}
            action = data.get('action', 'results')
            if action not in ('results', 'stop', 'resolve', 'magnet', 'download', 'delete') or (request.method == 'GET' and action != 'results'):
                raise ValueError('Ugyldig søgehandling.')
            try:
                offset = int(request.args.get('offset', 0)) if request.method == 'GET' else data.get('offset', 0)
                minimum = int(request.args.get('min_seeders', 0)) if request.method == 'GET' else 0
            except ValueError:
                raise ValueError('Ugyldig side eller minimum for seeders.') from None
            if not 0 <= minimum <= 1000000:
                raise ValueError('Minimum seeders skal være et helt tal mellem 0 og 1000000.')
            if time.monotonic() - job['last_active'] > 600 and action != 'delete':
                rpc('search-delete', job_data(job))
                del jobs[token]
                raise ValueError('Søgningen er udløbet. Søg igen.')
            if action == 'download':
                from torrent_search import integer
                selected = integer(offset)
                folder = data.get('retained')
                library = data.get('plex_library', '')
                if not isinstance(folder, str) or not folder.strip() or '/' in folder or folder.startswith('.'):
                    raise ValueError('Vælg en mappe i Behold.')
                if library not in ('', 'new-show', 'new-movie'):
                    raise ValueError('Vælg en gyldig bibliotekstype.')
                downloads = job.setdefault('downloads', {})
                if selected in downloads:
                    return jsonify({**downloads[selected], 'already_added': True})
                source = rpc('search-resolve', job_data(job, offset=selected))
                if source.get('_search_session'):
                    job['session'] = source['_search_session']
                payload = {key: source[key] for key in ('magnet', 'torrent') if source.get(key)}
                if len(payload) != 1:
                    raise ValueError('Søgeresultatet kunne ikke hentes.')
                # Search downloads always stop after completion and retain
                # their files. Browser-supplied seeding/conversion is ignored.
                result = rpc('add', {**payload, 'ratio_action': 'stop_keep', 'ratio_limit': 1.0, 'convert': False,
                                     'retained': folder, 'plex_library': library, 'only_if_missing': True})
                response = {**public(result), 'name': source.get('name', '')}
                downloads[selected] = response
                return jsonify(response)
            result = rpc('search-' + ('resolve' if action=='magnet' else action), job_data(job, offset=offset,
                         **({'min_seeders': minimum} if minimum else {})))
            if result.get('_search_session'):
                job['session'] = result['_search_session']
            if action=='magnet':
                import base64
                from torrent_meta import magnet_meta, torrent_magnet
                magnet=result.get('magnet')
                if magnet:
                    magnet_meta(magnet)
                elif result.get('torrent'):
                    magnet=torrent_magnet(base64.b64decode(result['torrent'],validate=True))
                else:
                    raise ValueError('Dette søgeresultat har ikke et magnetlink.')
                return jsonify(magnet=magnet)
            if action == 'delete':
                del jobs[token]
            return jsonify(public(result))

    app.register_blueprint(bp)
