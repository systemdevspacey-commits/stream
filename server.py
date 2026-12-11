import base64
import hashlib
import hmac
import json
import logging
import os
import pathlib
import re
import secrets
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie
from provider import WorkTV
from relay import Relay as Stream

ROOT = pathlib.Path(__file__).parent
DATA = ROOT / 'data'
DATA.mkdir(exist_ok=True)
PUBLIC = os.environ.get('PUBLIC_URL', 'https://reestrem.vext.lat').rstrip('/')
ADMIN_USER = os.environ.get('ADMIN_USER', 'admin')
ADMIN_PASSWORD = os.environ.get('ADMIN_PASSWORD', '')
if os.environ.get('SOURCE_PROVIDER') == 'xtream':
    from xtream_provider import Xtream
    provider = Xtream()
else:
    provider = WorkTV()
from supplemental_provider import Sources
provider = Sources(provider, DATA / 'public-tv.json')
lock = threading.RLock()
streams, viewers = {}, {}
sessions = {}
catalog_file = DATA / 'channels.json'
channels = json.loads(catalog_file.read_text()) if catalog_file.exists() else []


def can_start(channel):
    public = channel['id'].startswith('public-tv-')
    active = [c for c in channels if c['key'] in streams]
    if public:
        return sum(c['id'].startswith('public-tv-') for c in active) < int(os.environ.get('MAX_PUBLIC_CHANNELS', '2'))
    limit = min(int(os.environ.get('MAX_CHANNELS', '3')), provider.max_channels)
    return sum(not c['id'].startswith('public-tv-') for c in active) < limit


def save():
    temporary = catalog_file.with_suffix('.tmp')
    temporary.write_text(json.dumps(channels, ensure_ascii=False))
    temporary.chmod(0o600)
    temporary.replace(catalog_file)


def recover_failed_streams():
    with lock:
        for channel in channels:
            key = channel['key']
            worker = streams.get(key)
            if not channel['enabled'] or not worker or worker.status != 'erro no relay':
                continue
            if worker.thread.is_alive() or worker.poller.is_alive():
                continue
            try:
                replacement = Stream(channel, DATA / 'hls', provider.for_channel(channel))
            except Exception as error:
                logging.error('Falha ao reativar canal %s (%s)', channel['id'], type(error).__name__)
                continue
            replacement.diagnostics.append({'at': time.time(), 'stage': 'relay-restart',
                                            'error': worker.last_error})
            streams[key] = replacement
            logging.warning('Captura do canal %s reativada automaticamente', channel['id'])


def supervise_streams(stopping):
    while not stopping.wait(15):
        recover_failed_streams()


def synchronize():
    fresh = provider.primary.channels()
    with lock:
        # Include manual additions made while the subscription was loading.
        provider.reload()
        fresh += provider.public_channels()
        previous = {c['id']: c for c in channels}
        result = []
        for item in fresh:
            old = previous.get(item['id'], {})
            result.append({**item, 'key': old.get('key', secrets.token_hex(16)), 'enabled': old.get('enabled', False)})
            if old.get('cdn_pack_seconds'):
                result[-1]['cdn_pack_seconds'] = old['cdn_pack_seconds']
            if old.get('fallback_ids'):
                result[-1]['fallback_ids'] = old['fallback_ids']
        keys = {c['key'] for c in result}
        for key in list(streams):
            if key not in keys:
                streams.pop(key).stop()
        channels[:] = result
        save()


def add_channel(body):
    title, origin = body.get('title'), body.get('source_url')
    genre = body.get('genre', '')
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 120:
        raise ValueError('Informe um nome de até 120 caracteres.')
    if not isinstance(genre, str) or len(genre.strip()) > 80:
        raise ValueError('A categoria deve ter até 80 caracteres.')
    if not isinstance(origin, str) or not 1 <= len(origin.strip()) <= 2048:
        raise ValueError('Informe uma URL HLS de até 2048 caracteres.')
    origin = origin.strip()
    try:
        parsed = urllib.parse.urlsplit(origin)
        valid = parsed.scheme in ('http', 'https') and parsed.hostname and not parsed.username and not parsed.fragment
        parsed.port
    except ValueError:
        valid = False
    if not valid or any(c.isspace() or ord(c) < 32 for c in origin):
        raise ValueError('Use uma URL HLS HTTP ou HTTPS válida, sem fragmento ou usuário antes do domínio.')
    start = body.get('start', True)
    if not isinstance(start, bool):
        raise ValueError('Opção de transmissão inválida.')
    with lock:
        if any(row.get('source_url') == origin for row in provider.rows):
            raise ValueError('Esta origem já está cadastrada. Localize o canal no painel.')
        channel = {'id': 'public-tv-custom-' + secrets.token_hex(12),
                   'title': title.strip(), 'genre': genre.strip() or 'Adicionados por você',
                   'custom': True, 'key': secrets.token_hex(16), 'enabled': False}
        channel['enabled'] = start and can_start(channel)
        old_rows = list(provider.rows)
        provider.save_rows(old_rows + [{k:channel[k] for k in ('id','title','genre','custom')} | {'source_url': origin}])
        channels.append(channel)
        try:
            save()
        except Exception:
            channels.remove(channel)
            provider.save_rows(old_rows)
            raise
        message = 'Canal cadastrado. Clique em Transmitir para ativar o link.'
        if channel['enabled']:
            try:
                streams[channel['key']] = Stream(channel, DATA / 'hls', provider.for_channel(channel))
                message = 'Canal cadastrado. Preparando o sinal; aguarde o estado ao vivo.'
            except Exception:
                channel['enabled'] = False
                save()
                message = 'Canal cadastrado, mas não foi possível iniciar. Tente Transmitir novamente.'
        elif start:
            message = 'Canal cadastrado e link gerado. Limite de origens independentes ativas atingido; pare uma delas e clique em Transmitir.'
        return {'key': channel['key'], 'url': PUBLIC + '/live/' + channel['key'] + '/index.m3u8',
                'enabled': channel['enabled'], 'message': message}


class Handler(BaseHTTPRequestHandler):
    server_version = 'RESTREEM'

    def log_message(self, *args):
        pass  # URLs contêm tokens de reprodução; não registrar.

    def reply(self, status, data, kind='application/json', headers=None):
        if kind == 'application/json':
            data = json.dumps(data, ensure_ascii=False).encode()
        elif isinstance(data, str):
            data = data.encode()
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Frame-Options', 'DENY')
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def authenticated(self):
        expected = 'Basic ' + base64.b64encode((ADMIN_USER + ':' + ADMIN_PASSWORD).encode()).decode()
        if ADMIN_PASSWORD and hmac.compare_digest(self.headers.get('Authorization', ''), expected):
            return True
        with lock:
            return sessions.get(self.session_token(), 0) > time.time()

    def session_token(self):
        try:
            cookie = SimpleCookie(self.headers.get('Cookie', ''))
            return cookie['restreem_session'].value if 'restreem_session' in cookie else ''
        except Exception:
            return ''

    def authorize(self):
        if self.authenticated():
            return True
        self.reply(401, {'error': 'Autenticação necessária'})
        return False

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path in ('/login', '/login.css', '/login.js'):
            name, kind = {'/login': ('login.html', 'text/html; charset=utf-8'),
                          '/login.css': ('login.css', 'text/css; charset=utf-8'),
                          '/login.js': ('login.js', 'text/javascript; charset=utf-8')}[path]
            return self.reply(200, (ROOT / 'static' / name).read_bytes(), kind)
        if path == '/' and not self.authenticated():
            return self.reply(303, b'', 'text/plain', {'Location': '/login'})
        if path == '/healthz':
            return self.reply(200, {'ok': True})
        if path.startswith('/live/'):
            return self.live()
        watch = re.fullmatch(r'/watch/([a-f0-9]{32})', path)
        if watch:
            with lock:
                exists = any(c['key'] == watch[1] for c in channels)
            if not exists:
                return self.reply(404, {'error': 'Canal não encontrado'})
            return self.reply(200, (ROOT / 'static/watch.html').read_bytes(), 'text/html; charset=utf-8')
        player_assets = {'/watch.js': ('watch.js', 'text/javascript; charset=utf-8'),
                         '/vendor/hls-1.6.13.min.js': ('vendor/hls-1.6.13.min.js', 'text/javascript; charset=utf-8'),
                         '/vendor/hls-LICENSE.txt': ('vendor/hls-LICENSE.txt', 'text/plain; charset=utf-8')}
        if path in player_assets:
            asset, kind = player_assets[path]
            return self.reply(200, (ROOT / 'static' / asset).read_bytes(), kind)
        if not self.authorize():
            return
        if path == '/api/status':
            with lock:
                now = time.time()
                for key in list(viewers):
                    if now - viewers[key] > 30:
                        del viewers[key]
                rows = []
                for c in channels:
                    worker = streams.get(c['key'])
                    rows.append({**c, 'status': worker.status if worker else 'parado',
                        'retries': worker.retries if worker else 0,
                        'last_error': worker.last_error if worker else None,
                        'last_segment_at': worker.last_segment_at if worker else None,
                        'speed': worker.speed if worker else None,
                        'capture_mode': worker.mode if worker else 'relay',
                        'buffer_seconds': worker.buffer_seconds if worker else 0,
                        'gaps': worker.gaps if worker else 0,
                        'segment_count': worker.segment_count if worker else 0,
                        'player_recoveries': worker.player_recoveries if worker else 0,
                        'diagnostics': list(worker.diagnostics) if worker else [],
                        'using_fallback': bool(worker and worker.ingested_source_id and worker.ingested_source_id != c['id']),
                        'viewers': sum(key[0] == c['key'] for key in viewers),
                        'url': PUBLIC + '/live/' + c['key'] + '/index.m3u8'})
            return self.reply(200, {'channels': rows, 'updated': time.time()})
        if path == '/':
            return self.reply(200, (ROOT / 'static/index.html').read_bytes(), 'text/html; charset=utf-8')
        if path in ['/app.js', '/style.css']:
            return self.reply(200, (ROOT / 'static' / path[1:]).read_bytes(),
                'text/javascript; charset=utf-8' if path.endswith('.js') else 'text/css; charset=utf-8')
        self.reply(404, {'error': 'Não encontrado'})

    def do_POST(self):
        if self.path in ('/api/login', '/api/logout'):
            if self.headers.get('X-RESTREEM') != '1':
                return self.reply(403, {'error': 'Solicitação inválida'})
            if self.path == '/api/logout':
                with lock:
                    sessions.pop(self.session_token(), None)
                return self.reply(200, {'ok': True}, headers={'Set-Cookie': 'restreem_session=; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=0'})
            try:
                size = int(self.headers.get('Content-Length', 0))
                if not 0 < size <= 4096:
                    return self.reply(400, {'error': 'Solicitação inválida'})
                body = json.loads(self.rfile.read(size))
                valid = bool(ADMIN_PASSWORD) and hmac.compare_digest(str(body.get('username', '')).encode(), ADMIN_USER.encode())
                valid = hmac.compare_digest(str(body.get('password', '')).encode(), ADMIN_PASSWORD.encode()) and valid
            except (ValueError, AttributeError):
                return self.reply(400, {'error': 'Solicitação inválida'})
            if not valid:
                return self.reply(401, {'error': 'Usuário ou senha incorretos.'})
            token = secrets.token_hex(32)
            with lock:
                for old in list(sessions):
                    if sessions[old] <= time.time(): sessions.pop(old)
                sessions[token] = time.time() + 43200
            return self.reply(200, {'ok': True}, headers={'Set-Cookie': 'restreem_session='+token+'; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=43200'})
        if not self.authorize():
            return
        # Cross-site form submissions cannot issue admin mutations.
        if self.headers.get('X-RESTREEM') != '1':
            return self.reply(403, {'error': 'Cabeçalho de segurança ausente'})
        try:
            size = int(self.headers.get('Content-Length', 0))
            if size > 4096:
                return self.reply(413, {'error': 'Corpo muito grande'})
            body = json.loads(self.rfile.read(size) or '{}')
            if not isinstance(body, dict):
                return self.reply(400, {'error': 'Solicitação inválida'})
            if self.path == '/api/channels':
                try:
                    result = add_channel(body)
                except ValueError as error:
                    return self.reply(400, {'error': str(error)})
                return self.reply(201, result)
            elif self.path == '/api/sync':
                synchronize()
            elif self.path in ['/api/start', '/api/stop']:
                with lock:
                    channel = next((c for c in channels if c['key'] == body.get('key')), None)
                    if not channel:
                        return self.reply(404, {'error': 'Canal não encontrado'})
                    key = channel['key']
                    channel['enabled'] = self.path == '/api/start'
                    if channel['enabled'] and key not in streams:
                        if not can_start(channel):
                            channel['enabled'] = False
                            return self.reply(409, {'error': 'Limite de canais ativos atingido'})
                        streams[key] = Stream(channel, DATA / 'hls', provider.for_channel(channel))
                    elif not channel['enabled'] and key in streams:
                        streams.pop(key).stop()
                    save()
            else:
                return self.reply(404, {'error': 'Não encontrado'})
            self.reply(200, {'ok': True})
        except Exception as error:
            # Nunca transmitir URLs, cookies ou mensagens da origem ao navegador.
            code = getattr(error, 'code', None)
            self.reply(502, {'error': 'Falha na integração com a origem' + (f' (HTTP {code})' if code else '')})

    def live(self):
        parsed = urllib.parse.urlparse(self.path)
        match = re.fullmatch(r'/live/([a-f0-9]{32})/(index\.m3u8|[a-f0-9]{64}\.(?:ts|m4s|bin)|[a-f0-9]{32}-[0-9]+\.ts)', parsed.path)
        if not match:
            return self.reply(404, {'error': 'Não encontrado'})
        key, name = match.groups()
        with lock:
            worker = streams.get(key)
            if not worker or worker.status == 'parado':
                return self.reply(503, {'error': 'Canal inativo'}, headers={'Retry-After': '5'})
            preparing = worker.status in ('conectando', 'iniciando', 'preparando buffer')
        file = DATA / 'hls' / key / name
        try:
            if preparing or name.endswith('.m3u8'):
                # The last published window can still serve viewers during recovery.
                if time.time() - (file.parent / 'index.m3u8').stat().st_mtime > 35:
                    raise FileNotFoundError()
            data = file.read_bytes()
            if name.endswith('.m3u8') and data.count(b'#EXTINF:') < 3:
                raise FileNotFoundError()
        except FileNotFoundError:
            message = 'Preparando buffer do canal' if preparing else 'Aguardando sinal'
            return self.reply(503, {'error': message}, headers={'Retry-After': '3'})
        sid = urllib.parse.parse_qs(parsed.query).get('sid', [''])[0]
        if not re.fullmatch(r'[a-f0-9]{32}', sid):
            identity = self.client_address[0] + '\n' + self.headers.get('User-Agent', '')
            sid = hmac.new(ADMIN_PASSWORD.encode(), identity.encode(), hashlib.sha256).hexdigest()[:32]
        if name.endswith('.m3u8'):
            data = '\n'.join(line + '?sid=' + sid if line and not line.startswith('#') else re.sub(r'URI="([^"]+)"', lambda m: 'URI="' + m[1] + '?sid=' + sid + '"', line)
                             for line in data.decode().splitlines()) + '\n'
        else:
            with lock:
                viewers[key, sid] = time.time()
        self.reply(200, data, 'application/vnd.apple.mpegurl' if name.endswith('.m3u8') else ('video/mp2t' if name.endswith('.ts') else 'application/octet-stream'),
                   {'Access-Control-Allow-Origin': '*'})


if __name__ == '__main__':
    if len(ADMIN_PASSWORD) < 16:
        raise SystemExit('Defina ADMIN_PASSWORD com pelo menos 16 caracteres.')
    for channel in channels:
        if channel['enabled'] and can_start(channel):
            streams[channel['key']] = Stream(channel, DATA / 'hls', provider.for_channel(channel))
    stopping = threading.Event()
    supervisor = threading.Thread(target=supervise_streams, args=(stopping,), daemon=True)
    supervisor.start()
    try:
        ThreadingHTTPServer((os.environ.get('BIND', '127.0.0.1'), int(os.environ.get('PORT', '8080'))), Handler).serve_forever()
    finally:
        stopping.set()
        supervisor.join()
        for stream in list(streams.values()):
            stream.stop()
