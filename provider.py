import http.cookiejar
import json
import os
import threading
import urllib.error
import urllib.parse
import urllib.request


class WorkTV:
    def __init__(self):
        self.base = 'https://worktv.com.br'
        self.cookies = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookies))
        self.lock = threading.RLock()
        self.authenticated = False

    def request(self, path, body=None):
        request = urllib.request.Request(self.base + '/api' + path,
            data=None if body is None else json.dumps(body).encode(),
            headers={'Content-Type': 'application/json', 'X-Requested-With': 'VYRA',
                     'User-Agent': 'RESTREEM/1.0', 'Origin': self.base})
        with self.opener.open(request, timeout=25) as response:
            return json.load(response)

    def call(self, path, body=None):
        with self.lock:
            if not self.authenticated:
                result = self.request('/auth/login', {'email': os.environ['WORKTV_EMAIL'], 'password': os.environ['WORKTV_PASSWORD']})
                if result.get('mfa_required') or result.get('first_access_required'):
                    raise RuntimeError('A conta exige autenticação adicional na WorkTV.')
                self.authenticated = True
            try:
                return self.request(path, body)
            except urllib.error.HTTPError as error:
                if error.code == 401:
                    self.authenticated = False
                raise

    def channels(self):
        result = self.call('/catalog?view=channel-map')
        if result.get('complete') is False:
            raise RuntimeError('Catálogo parcial: é necessário adaptar a paginação da WorkTV.')
        return [{'id': str(item['id']), 'title': item['title'], 'genre': item.get('genre', '')}
                for item in result['items'] if item.get('kind') == 'channel']

    def resolve(self, channel):
        result = self.call('/play/' + urllib.parse.quote(channel, safe=''))
        url = urllib.parse.urljoin(self.base, result['url'])
        if urllib.parse.urlparse(url).scheme != 'https':
            raise RuntimeError('A origem deve usar HTTPS.')
        return url

    def ffmpeg_cookies(self):
        with self.lock:
            return '\n'.join(f'{c.name}={c.value}; path={c.path}; domain={c.domain};' for c in self.cookies)
