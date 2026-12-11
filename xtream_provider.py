"""TV-only Xtream provider; optional upstream routing retains the allowed DNS name."""
import http.client
import json
import os
import re
import socket
import threading
import unicodedata
import time
from collections import deque
import urllib.parse
import urllib.request


def normalized(value):
    return ''.join(c for c in unicodedata.normalize('NFKD', str(value))
                   if not unicodedata.combining(c)).lower()


class RequestGate:
    """Bounded FIFO admission: a fast downloader cannot starve playlist polls."""
    def __init__(self, limit=3, timeout=20):
        self.available = limit
        self.timeout = timeout
        self.waiters = deque()
        self.condition = threading.Condition()

    def __enter__(self):
        ticket = object()
        deadline = time.monotonic() + self.timeout
        with self.condition:
            self.waiters.append(ticket)
            try:
                while not self.available or self.waiters[0] is not ticket:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError('Tempo esgotado na fila de captura')
                    self.condition.wait(remaining)
                self.waiters.popleft()
                self.available -= 1
            except BaseException:
                self.waiters.remove(ticket)
                self.condition.notify_all()
                raise
            self.condition.notify_all()
        return self

    def __exit__(self, *exc):
        with self.condition:
            self.available += 1
            self.condition.notify_all()


class Xtream:
    fetch_workers = 2
    initial_segments = 3
    def __init__(self):
        self.base = os.environ['IPTV_BASE_URL'].rstrip('/')
        parsed = urllib.parse.urlparse(self.base)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username:
            raise ValueError('Endereço de origem inválido')
        self.username, self.password = os.environ['IPTV_USERNAME'], os.environ['IPTV_PASSWORD']
        self.authenticated = True
        self.max_channels = 3
        self.gate = RequestGate(3)
        upstream = os.environ.get('IPTV_UPSTREAM_IP')
        hostname = parsed.hostname
        def connection(cls):
            def create(host, **kwargs):
                conn = cls(host, **kwargs)
                if upstream and conn.host == hostname:
                    def connect(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
                        return socket.create_connection((upstream, address[1]), timeout, source_address)
                    conn._create_connection = connect
                return conn
            return create
        class HTTP(urllib.request.HTTPHandler):
            def http_open(self, req):
                return self.do_open(connection(http.client.HTTPConnection), req)
        class HTTPS(urllib.request.HTTPSHandler):
            def https_open(self, req):
                return self.do_open(connection(http.client.HTTPSConnection), req,
                                    context=self._context)
        self.opener = urllib.request.build_opener(HTTP(), HTTPS())

    def _fetch(self, url):
        # Gate covers the entire response, not just connection establishment.
        with self.gate:
            req = urllib.request.Request(url, headers={'User-Agent': 'RESTREEM/3.0',
                'Accept': '*/*', 'Referer': self.base + '/'})
            with self.opener.open(req, timeout=25) as response:
                data = response.read(64 * 1024 * 1024 + 1)
                length = response.headers.get('Content-Length')
                if not data or len(data) > 64 * 1024 * 1024:
                    raise ValueError('Resposta vazia ou muito grande da origem')
                if length and len(data) != int(length):
                    raise OSError('Download incompleto')
                return data, response.geturl()

    def fetch(self, url):
        return self._fetch(url)[0]

    def playlist(self, url):
        data, final_url = self._fetch(url)
        return data.decode('utf-8-sig'), final_url

    def call(self, action=None):
        params = {'username': self.username, 'password': self.password}
        if action: params['action'] = action
        try:
            return json.loads(self.fetch(self.base + '/player_api.php?' + urllib.parse.urlencode(params)))
        except (ValueError, UnicodeError):
            raise ValueError('A origem não retornou uma API IPTV válida') from None

    def channels(self):
        account = self.call().get('user_info', {})
        if str(account.get('auth')) != '1' or account.get('status') != 'Active':
            raise ValueError('Conta IPTV não está ativa')
        self.max_channels = min(3, max(1, int(account.get('max_connections') or 3)))
        categories = self.call('get_live_categories')
        rows = self.call('get_live_streams')
        if not isinstance(categories, list) or not isinstance(rows, list):
            raise ValueError('Catálogo IPTV inválido')
        groups = {str(c['category_id']): c['category_name'] for c in categories}
        result, seen = [], set()
        for row in rows:
            if row.get('stream_type') != 'live': continue
            if str(row.get('is_adult', '0')) == '1': continue
            title = str(row.get('name', '')).strip()
            genre = groups.get(str(row.get('category_id')), '')
            # The live endpoint may also include radio and adult bouquets.
            if re.search(r'\b(radios?|adultos?|adult|xxx|porn\w*)\b|\+18', normalized(genre+' '+title)):
                continue
            identity = str(row.get('stream_id', ''))
            if not identity.isdigit() or identity in seen or not title: continue
            seen.add(identity)
            result.append({'id': 'xtream-live-'+identity, 'title': title, 'genre': genre})
        if not result: raise ValueError('A origem não retornou canais de TV')
        return result

    def resolve(self, channel):
        match = re.fullmatch(r'xtream-live-(\d+)', channel)
        if not match: raise ValueError('Identificador de canal de TV inválido')
        parts = [urllib.parse.quote(v, safe='') for v in (self.username, self.password, match[1])]
        return self.base + '/' + '/'.join(parts) + '.m3u8'
