"""Supplementary public TV sources, isolated from the subscription credentials."""
import json
import http.client
import pathlib
import socket
import urllib.parse
import urllib.request


def ipv4_connection(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
    # This origin advertises IPv6 but its IPv6 route times out on this server.
    # Resolve the original hostname normally; TLS still verifies that hostname.
    error = None
    for family, kind, proto, _, endpoint in socket.getaddrinfo(
            address[0], address[1], socket.AF_INET, socket.SOCK_STREAM):
        sock = socket.socket(family, kind, proto)
        try:
            if timeout is not socket._GLOBAL_DEFAULT_TIMEOUT: sock.settimeout(timeout)
            if source_address: sock.bind(source_address)
            sock.connect(endpoint)
            return sock
        except OSError as exc:
            error = exc
            sock.close()
    raise error or OSError('Origem sem endereço IPv4')


class PublicHTTPS(urllib.request.HTTPSHandler):
    def https_open(self, req):
        def connection(host, **kwargs):
            conn = http.client.HTTPSConnection(host, **kwargs)
            if conn.host == 'cdn.live.br1.jmvstream.com':
                conn._create_connection = ipv4_connection
            return conn
        return self.do_open(connection, req, context=self._context)

class PublicTV:
    authenticated = True
    def __init__(self, rows):
        self.rows = {r['id']: r for r in rows}
        self.opener = urllib.request.build_opener(PublicHTTPS())

    def resolve(self, channel):
        url = self.rows[channel]['source_url']
        if urllib.parse.urlparse(url).scheme not in ('http', 'https'):
            raise ValueError('Protocolo de canal inválido')
        return url

    def _fetch(self, url):
        request=urllib.request.Request(url,headers={'User-Agent':'Mozilla/5.0','Accept':'*/*'})
        with self.opener.open(request,timeout=25) as response:
            data=response.read(64*1024*1024+1)
            if not data or len(data)>64*1024*1024:
                raise ValueError('Resposta de mídia inválida')
            length=response.headers.get('Content-Length')
            if length and len(data)!=int(length):raise OSError('Download incompleto')
            return data,response.geturl()

    def fetch(self,url):return self._fetch(url)[0]
    def playlist(self,url):
        data,url=self._fetch(url)
        return data.decode('utf-8-sig'),url

class Sources:
    def __init__(self, primary, file):
        self.primary=primary
        self.file=pathlib.Path(file)
        self.reload()

    @property
    def max_channels(self):return getattr(self.primary,'max_channels',3)

    def reload(self):
        self.rows=json.loads(self.file.read_text()) if self.file.exists() else []
        self.public=PublicTV(self.rows)
        from globo_source import GloboLive
        self.globo=GloboLive([r for r in self.rows if r.get('globo_video_id')])

    def for_channel(self, channel):
        if channel['id'] in self.globo.rows:
            return self.globo
        return self.public if channel['id'].startswith('public-tv-') else self.primary

    def channels(self):
        fresh=self.primary.channels()
        self.reload()
        return fresh+self.public_channels()

    def public_channels(self):
        return [{k:r[k] for k in ('id','title','genre','custom') if k in r} for r in self.rows]

    def save_rows(self, rows):
        temporary=self.file.with_suffix('.tmp')
        temporary.write_text(json.dumps(rows,ensure_ascii=False))
        temporary.chmod(0o600)
        temporary.replace(self.file)
        self.reload()
