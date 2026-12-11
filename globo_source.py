"""Anonymous playback sessions for public, unencrypted G1 live broadcasts."""
import json
import http.client
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid


class GloboMedia:
    """Keep one verified HTTP connection per ingest thread; bound slow downloads."""
    timeout = 8
    deadline = 12
    max_bytes = 64 * 1024 * 1024

    def __init__(self):
        self.local = threading.local()

    def close(self):
        connection = getattr(self.local, 'connection', None)
        if connection:
            connection.close()
        self.local.connection = None

    def connection(self, parsed):
        origin = (parsed.scheme, parsed.hostname, parsed.port)
        connection = getattr(self.local, 'connection', None)
        if connection is None or getattr(self.local, 'origin', None) != origin:
            self.close()
            factory = http.client.HTTPSConnection if parsed.scheme == 'https' else http.client.HTTPConnection
            connection = factory(parsed.hostname, parsed.port, timeout=self.timeout)
            if parsed.hostname.endswith('.video.globo.com'):
                from supplemental_provider import ipv4_connection
                connection._create_connection = ipv4_connection
            self.local.origin, self.local.connection = origin, connection
        return connection

    def fetch(self, url):
        for redirect in range(6):
            parsed = urllib.parse.urlsplit(url)
            if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError('Protocolo de mídia inválido')
            path = urllib.parse.urlunsplit(('', '', parsed.path or '/', parsed.query, ''))
            for attempt in range(2):
                connection = self.connection(parsed)
                began = time.monotonic()
                try:
                    if connection.sock:
                        connection.sock.settimeout(self.timeout)
                    connection.request('GET', path, headers={'User-Agent': 'Mozilla/5.0',
                        'Accept': '*/*', 'Referer': 'https://g1.globo.com/'})
                    read_socket = connection.sock
                    response = connection.getresponse()
                    if response.status in (301, 302, 303, 307, 308):
                        location = response.headers.get('Location')
                        self.close()
                        if not location or redirect == 5:
                            raise ValueError('Redirecionamento de mídia G1 inválido')
                        url = urllib.parse.urljoin(url, location)
                        break
                    if response.status != 200:
                        raise urllib.error.HTTPError(url, response.status, 'Erro de mídia G1', {}, None)
                    chunks, size = [], 0
                    while True:
                        remaining = self.deadline - (time.monotonic() - began)
                        if remaining <= 0:
                            raise TimeoutError('Prazo de download G1 excedido')
                        if read_socket:
                            read_socket.settimeout(min(self.timeout, remaining))
                        chunk = response.read1(min(65536, self.max_bytes + 1 - size))
                        if time.monotonic() - began > self.deadline:
                            raise TimeoutError('Prazo de download G1 excedido')
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > self.max_bytes:
                            raise ValueError('Resposta de mídia G1 inválida')
                        chunks.append(chunk)
                    length = response.headers.get('Content-Length')
                    if not size or (length and size != int(length)):
                        raise OSError('Download incompleto')
                    response.close()
                    return b''.join(chunks), url
                except Exception as error:
                    self.close()
                    # A closed keep-alive or a failed transfer gets one fresh
                    # connection. HTTP errors go to the relay's source renewal.
                    if (attempt or isinstance(error, (urllib.error.HTTPError, ValueError))
                            or not isinstance(error, (OSError, http.client.HTTPException))):
                        raise


class GloboLive:
    authenticated = True
    initial_segments = 4
    fetch_workers = 2

    def __init__(self, rows):
        self.rows = {r['id']: r for r in rows}
        self.opener = urllib.request.build_opener()
        self.media = GloboMedia()
        self.lock = threading.Lock()
        self.sources = {}
        self.positions = {}

    def resolve(self, channel):
        video = str(self.rows[channel]['globo_video_id'])
        if not re.fullmatch(r'\d{7,12}', video):
            raise ValueError('Identificador de vídeo G1 inválido')
        with self.lock:
            # Try the other CDN supplied by the session before requesting a new one.
            sources = self.sources.get(channel, [])
            position = self.positions.get(channel, 0)
            if position < len(sources):
                self.positions[channel] = position + 1
                return sources[position]
            payload = {'player_type': 'desktop', 'video_id': video,
                       'quality': 'mid', 'content_protection': 'widevine',
                       'vsid': str(uuid.uuid4()), 'consumption': 'streaming',
                       'capabilities': {'low_latency': False}, 'tz': '-03:00', 'version': 1}
            request = urllib.request.Request('https://playback.video.globo.com/v4/video-session',
                data=json.dumps(payload).encode(), headers={
                    'Content-Type': 'application/json', 'User-Agent': 'Mozilla/5.0',
                    'Origin': 'https://g1.globo.com', 'Referer': 'https://g1.globo.com/'})
            with self.opener.open(request, timeout=25) as response:
                data = json.loads(response.read(2 * 1024 * 1024))
            metadata, resource = data.get('metadata', {}), data.get('resource', {})
            if resource.get('drm_protection_enabled') or metadata.get('encrypted'):
                raise ValueError('Origem G1 protegida não suportada')
            if metadata.get('subscriber_only') or metadata.get('kind') != 'live':
                raise ValueError('A origem G1 não é uma transmissão pública ao vivo')
            sources = []
            for source in data.get('sources', []):
                url = source.get('url', '')
                parsed = urllib.parse.urlsplit(url)
                if parsed.scheme == 'https' and parsed.hostname and parsed.path.endswith('.m3u8'):
                    sources.append(url)
            if not sources:
                raise ValueError('G1 não disponibilizou uma origem HLS ao vivo')
            self.sources[channel] = sources
            self.positions[channel] = 1
            return sources[0]

    def _fetch(self, url):
        return self.media.fetch(url)

    def fetch(self, url):
        return self._fetch(url)[0]

    def playlist(self, url):
        data, final = self._fetch(url)
        return data.decode('utf-8-sig'), final
