import base64
import json
import os
import pathlib
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import Mock, patch

os.environ['ADMIN_PASSWORD'] = 'test-password-at-least-16'
import server
from provider import WorkTV


class ProviderTests(unittest.TestCase):
    def test_only_tv_and_normal_playback(self):
        provider = WorkTV()
        provider.call = Mock(return_value={'items': [
            {'id':'tv1','kind':'channel','title':'TV'},
            {'id':'movie1','kind':'movie','title':'Movie'},
            {'id':'series1','kind':'series','title':'Series'}]})
        self.assertEqual([c['id'] for c in provider.channels()], ['tv1'])
        provider.call.assert_called_with('/catalog?view=channel-map')
        provider.call.return_value = {'url':'/api/iptv/media/token/index.m3u8'}
        self.assertEqual(provider.resolve('tv1'), 'https://worktv.com.br/api/iptv/media/token/index.m3u8')
        provider.call.assert_called_with('/play/tv1')

    def test_expired_login_requires_reauthentication(self):
        provider = WorkTV()
        provider.authenticated = True
        provider.request = Mock(side_effect=urllib.error.HTTPError('',401,'expired',{},None))
        with self.assertRaises(urllib.error.HTTPError):
            provider.call('/play/tv1')
        self.assertFalse(provider.authenticated)


class RecoveryTests(unittest.TestCase):
    def test_only_enabled_channels_with_a_fully_stopped_failed_worker_restart(self):
        names = ('failed', 'still_stopping', 'live', 'disabled', 'absent')
        channels = [{'id': key, 'key': key, 'enabled': key != 'disabled'} for key in names]
        workers = {key: Mock(status='erro no relay', last_error='TimeoutExpired') for key in names[:-1]}
        for worker in workers.values():
            worker.thread.is_alive.return_value = worker.poller.is_alive.return_value = False
        workers['still_stopping'].poller.is_alive.return_value = True
        workers['live'].status = 'ao vivo'
        with patch.object(server, 'channels', channels), patch.object(server, 'streams', workers), patch.object(
                server, 'Stream') as start:
            start.side_effect = OSError('temporary')
            server.recover_failed_streams()
            self.assertEqual(workers['failed'].status, 'erro no relay')
            start.side_effect = None
            start.return_value.status = 'preparando buffer'
            server.recover_failed_streams()
            server.recover_failed_streams()
            self.assertEqual([call.args[0]['id'] for call in start.call_args_list], ['failed', 'failed'])
            self.assertIs(workers['failed'], start.return_value)
            self.assertNotIn('absent', workers)


class HTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.admin_user = patch.object(server, 'ADMIN_USER', 'admin')
        cls.admin_password = patch.object(server, 'ADMIN_PASSWORD', 'test-password-at-least-16')
        cls.admin_user.start()
        cls.admin_password.start()
        cls.temp = tempfile.TemporaryDirectory()
        cls.original_data = server.DATA
        server.DATA = pathlib.Path(cls.temp.name)
        cls.key = 'a' * 32
        directory = server.DATA / 'hls' / cls.key
        directory.mkdir(parents=True)
        cls.segment = 'b' * 32 + '-000000001.ts'
        (directory/'index.m3u8').write_text('#EXTM3U\n#EXT-X-TARGETDURATION:4\n'+('#EXTINF:4,\n'+cls.segment+'\n')*3)
        (directory/cls.segment).write_bytes(b'test-segment')
        server.streams[cls.key] = Mock(status='ao vivo')
        cls.http = server.ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
        cls.thread = threading.Thread(target=cls.http.serve_forever,daemon=True)
        cls.thread.start()
        cls.origin = 'http://127.0.0.1:'+str(cls.http.server_port)

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()
        cls.http.server_close()
        server.streams.clear()
        server.viewers.clear()
        server.DATA = cls.original_data
        cls.temp.cleanup()
        cls.admin_password.stop()
        cls.admin_user.stop()

    def test_admin_is_private(self):
        with self.assertRaises(urllib.error.HTTPError) as result:
            urllib.request.urlopen(self.origin+'/api/status')
        self.assertEqual(result.exception.code,401)

    def test_csrf_rejected(self):
        token=base64.b64encode(('admin:'+server.ADMIN_PASSWORD).encode()).decode()
        request=urllib.request.Request(self.origin+'/api/sync',data=b'{}',headers={'Authorization':'Basic '+token})
        with self.assertRaises(urllib.error.HTTPError) as result:
            urllib.request.urlopen(request)
        self.assertEqual(result.exception.code,403)

    def test_public_playlist_session_and_segment(self):
        with urllib.request.urlopen(self.origin+'/live/'+self.key+'/index.m3u8') as response:
            self.assertEqual(response.geturl(),self.origin+'/live/'+self.key+'/index.m3u8')
            self.assertEqual(response.status,200)
            self.assertEqual(response.headers.get_content_type(),'application/vnd.apple.mpegurl')
            content=response.read().decode()
        segment=next(line for line in content.splitlines() if line and not line.startswith('#'))
        self.assertIn('?sid=',segment)
        with urllib.request.urlopen(self.origin+'/live/'+self.key+'/'+segment) as response:
            self.assertEqual(response.read(),b'test-segment')
        self.assertEqual(len(server.viewers),1)

    def test_traversal_rejected(self):
        with self.assertRaises(urllib.error.HTTPError) as result:
            urllib.request.urlopen(self.origin+'/live/'+self.key+'/../../.env')
        self.assertEqual(result.exception.code,404)

    def test_form_login_session_expiry_and_logout(self):
        def post(path, body, cookie=''):
            return urllib.request.urlopen(urllib.request.Request(self.origin+path,
                data=json.dumps(body).encode(),headers={'X-RESTREEM':'1','Cookie':cookie}))
        with self.assertRaises(urllib.error.HTTPError) as error:
            post('/api/login', {'username':'admin','password':'wrong'})
        self.assertEqual(error.exception.code,401)
        with post('/api/login',{'username':'admin','password':server.ADMIN_PASSWORD}) as response:
            header=response.headers['Set-Cookie']
        for flag in ['HttpOnly','Secure','SameSite=Strict']:self.assertIn(flag,header)
        cookie=header.split(';')[0]
        def get():return urllib.request.urlopen(urllib.request.Request(self.origin+'/api/status',headers={'Cookie':cookie}))
        with get() as response:self.assertEqual(response.status,200)
        token=cookie.split('=',1)[1]
        server.sessions[token]=time.time()-1
        with self.assertRaises(urllib.error.HTTPError):get()
        server.sessions[token]=time.time()+60
        with post('/api/logout',{},cookie) as response:self.assertEqual(response.status,200)
        with self.assertRaises(urllib.error.HTTPError):get()

    def test_root_shows_login_without_browser_auth_prompt(self):
        with urllib.request.urlopen(self.origin+'/') as response:
            self.assertTrue(response.geturl().endswith('/login'))
            self.assertIn(b'login-form',response.read())

    def test_stale_playlist_unavailable(self):
        file=server.DATA/'hls'/self.key/'index.m3u8'
        os.utime(file,(time.time()-100,time.time()-100))
        try:
            with self.assertRaises(urllib.error.HTTPError) as result:
                urllib.request.urlopen(self.origin+'/live/'+self.key+'/index.m3u8')
            self.assertEqual(result.exception.code,503)
        finally:
            os.utime(file,None)

    def test_preparing_worker_serves_only_a_recent_window(self):
        playlist = server.DATA / 'hls' / self.key / 'index.m3u8'
        public = self.origin + '/live/' + self.key + '/'
        with patch.object(server.streams[self.key], 'status', 'preparando buffer'):
            try:
                for resource in ('index.m3u8', self.segment):
                    with urllib.request.urlopen(public + resource) as response:
                        self.assertEqual(response.status, 200)
                os.utime(playlist, (time.time() - 100,) * 2)
                for resource in ('index.m3u8', self.segment):
                    with self.assertRaises(urllib.error.HTTPError) as error:
                        urllib.request.urlopen(public + resource)
                    self.assertEqual(error.exception.code, 503)
            finally:
                os.utime(playlist, None)

    def test_public_watch_page_and_player_assets(self):
        with patch.object(server, 'channels', [{'key': self.key}]):
            with urllib.request.urlopen(self.origin+'/watch/'+self.key) as response:
                self.assertIn(b'/watch.js', response.read())
        with urllib.request.urlopen(self.origin+'/watch.js') as response:
            self.assertIn(b'Tentando reconectar automaticamente', response.read())
        with self.assertRaises(urllib.error.HTTPError) as result:
            urllib.request.urlopen(self.origin+'/watch/'+'f'*32)
        self.assertEqual(result.exception.code,404)


if __name__ == '__main__':
    unittest.main()
