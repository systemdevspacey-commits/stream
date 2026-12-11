"""Fetch authorized HLS segments ahead of the local remuxer."""
import concurrent.futures
import hashlib
import pathlib
import re
import threading
import time
import urllib.parse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer


class SourceBuffer:
    def __init__(self, provider, channel, root):
        self.provider, self.channel = provider, channel
        self.root = pathlib.Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.playlist = self.root / 'source.m3u8'
        self.stop_event = threading.Event()
        self.ready = threading.Event()
        self.last_update = 0
        self.error = None
        root_directory = str(self.root)
        class LocalMedia(SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=root_directory, **kwargs)

            def log_message(self, *args):
                pass

            def do_GET(self):
                if not re.fullmatch(r'/(source\.m3u8|[a-f0-9]{64}\.bin)', self.path):
                    self.send_error(404)
                    return
                super().do_GET()

            def end_headers(self):
                self.send_header('Cache-Control', 'no-store')
                super().end_headers()
        self.http = ThreadingHTTPServer(('127.0.0.1', 0), LocalMedia)
        self.http_thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.http_thread.start()
        self.url = f'http://127.0.0.1:{self.http.server_port}/source.m3u8'
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def fetch(self, url):
        with self.provider.opener.open(url, timeout=15) as response:
            return response.read()

    def rewrite(self, body, base):
        assets = {}
        def local(uri):
            url = urllib.parse.urljoin(base, uri)
            if urllib.parse.urlparse(url).scheme not in ('http', 'https'):
                raise RuntimeError('Protocolo de mídia não suportado')
            name = hashlib.sha256(url.encode()).hexdigest() + '.bin'
            assets[name] = url
            return name
        output = []
        for line in body.splitlines():
            if line and not line.startswith('#'):
                line = local(line)
            elif 'URI="' in line:
                line = re.sub(r'URI="([^"]+)"', lambda m: 'URI="' + local(m.group(1)) + '"', line)
            output.append(line)
        return '\n'.join(output) + '\n', assets

    def run(self):
        url = None
        failures = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            while not self.stop_event.is_set():
                try:
                    if not url:
                        url = self.provider.resolve(self.channel)
                    body = self.fetch(url).decode()
                    if '#EXT-X-STREAM-INF:' in body:
                        if '#EXT-X-MEDIA:' in body:
                            raise RuntimeError('Playlist com faixas separadas requer adaptação')
                        variant = next(x for x in body.splitlines() if x and not x.startswith('#'))
                        url = urllib.parse.urljoin(url, variant)
                        body = self.fetch(url).decode()
                    if not body.startswith('#EXTM3U') or '#EXTINF:' not in body:
                        raise RuntimeError('Playlist de mídia inválida')
                    output, assets = self.rewrite(body, url)
                    def download(item):
                        name, address = item
                        path = self.root / name
                        if not path.exists():
                            data = self.fetch(address)
                            if not data:
                                raise RuntimeError('Segmento vazio')
                            temporary = path.with_suffix('.tmp')
                            temporary.write_bytes(data)
                            temporary.replace(path)
                    list(pool.map(download, assets.items()))
                    temporary = self.playlist.with_suffix('.tmp')
                    temporary.write_text(output)
                    temporary.replace(self.playlist)
                    self.last_update = time.time()
                    self.error = None
                    self.ready.set()
                    failures = 0
                    for path in self.root.glob('*.bin'):
                        if path.name not in assets and time.time() - path.stat().st_mtime > 300:
                            path.unlink(missing_ok=True)
                except Exception as error:
                    failures += 1
                    self.error = 'HTTP ' + str(error.code) if hasattr(error, 'code') else type(error).__name__
                    if failures >= 2:
                        url = None
                self.stop_event.wait(2 if not failures else min(2 * failures, 10))

    def stop(self):
        self.stop_event.set()
        self.http.shutdown()
        self.http.server_close()
        self.thread.join(timeout=20)
