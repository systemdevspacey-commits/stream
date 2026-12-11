import base64
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest.mock import Mock, patch
import server
from supplemental_provider import Sources


class ManualChannelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.temp.name)
        self.primary = Mock(max_channels=3)
        self.primary.channels.return_value = []
        self.sources = Sources(self.primary, self.root/'sources.json')
        self.worker = Mock(status='preparando buffer')
        self.patches = [patch.object(server, 'provider', self.sources),
                        patch.object(server, 'channels', []), patch.object(server, 'streams', {}),
                        patch.object(server, 'DATA', self.root),
                        patch.object(server, 'catalog_file', self.root/'channels.json'),
                        patch.object(server, 'ADMIN_PASSWORD', 'test-admin-password-123'),
                        patch.object(server, 'Stream', return_value=self.worker)]
        for p in self.patches: p.start()
        self.http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.base = 'http://127.0.0.1:'+str(self.http.server_port)
        token = base64.b64encode((server.ADMIN_USER+':'+server.ADMIN_PASSWORD).encode()).decode()
        self.headers = {'Authorization':'Basic '+token, 'X-RESTREEM':'1', 'Content-Type':'application/json'}
        self.body = {'title':'Minha TV', 'source_url':'https://example.test/live?token=private-secret', 'start':False}

    def tearDown(self):
        self.http.shutdown(); self.http.server_close()
        for p in reversed(self.patches): p.stop()
        self.temp.cleanup()

    def post(self, body, headers=None):
        req = urllib.request.Request(self.base+'/api/channels', data=json.dumps(body).encode(),
                                     headers=self.headers if headers is None else headers)
        return urllib.request.urlopen(req)

    def test_private_origin_persistent_public_key_and_sync(self):
        with self.post(self.body) as response:
            self.assertEqual(response.status, 201)
            data = json.load(response)
        self.assertTrue(data['url'].endswith('/'+data['key']+'/index.m3u8'))
        self.assertNotIn('private-secret', json.dumps(data))
        before = server.channels[0].copy()
        self.assertFalse(before['enabled'])
        self.assertNotIn('source_url', before)
        self.assertEqual(self.sources.file.stat().st_mode & 0o777, 0o600)
        reloaded = Sources(self.primary, self.sources.file)
        self.assertEqual(reloaded.for_channel(before).resolve(before['id']), self.body['source_url'])
        server.synchronize()
        self.assertEqual(server.channels[0], before)
        self.assertNotIn('private-secret', server.catalog_file.read_text())

    def test_start_isolated_from_subscription_and_stoppable(self):
        with self.post(dict(self.body, start=True)) as response: data = json.load(response)
        self.assertTrue(data['enabled'])
        server.Stream.assert_called_once()
        self.assertIs(server.Stream.call_args.args[2], self.sources.public)
        req = urllib.request.Request(self.base+'/api/stop', data=json.dumps({'key':data['key']}).encode(), headers=self.headers)
        with urllib.request.urlopen(req) as response: self.assertEqual(response.status, 200)
        self.worker.stop.assert_called_once()
        self.assertFalse(server.channels[0]['enabled'])

    def test_capacity_saves_channel_without_overriding_limit(self):
        with patch.dict('os.environ', {'MAX_PUBLIC_CHANNELS':'0'}):
            with self.post(dict(self.body, start=True)) as response: data = json.load(response)
        self.assertFalse(data['enabled'])
        self.assertIn('Limite', data['message'])
        server.Stream.assert_not_called()
        self.assertEqual(len(server.channels), 1)

    def test_auth_and_csrf_required(self):
        for headers, code in [({},401), ({'Authorization':self.headers['Authorization']},403)]:
            with self.assertRaises(urllib.error.HTTPError) as e: self.post(self.body, headers)
            self.assertEqual(e.exception.code, code)
        self.assertFalse(self.sources.file.exists())

    def test_invalid_inputs_and_duplicate_do_not_create_records(self):
        for body in [[], dict(self.body,title=' '), dict(self.body,source_url='file:///etc/passwd'),
                     dict(self.body,source_url='https://example.test:bad/live'), dict(self.body,start='yes')]:
            with self.assertRaises(urllib.error.HTTPError) as e: self.post(body)
            self.assertEqual(e.exception.code,400)
        with self.post(self.body) as response: self.assertEqual(response.status,201)
        with self.assertRaises(urllib.error.HTTPError) as e: self.post(self.body)
        self.assertEqual(e.exception.code,400)
        self.assertEqual(len(server.channels),1)

    def test_catalog_write_failure_rolls_back_source(self):
        with patch.object(server,'save',side_effect=OSError('secret-path')):
            with self.assertRaises(urllib.error.HTTPError) as e:self.post(self.body)
        self.assertEqual(e.exception.code,502)
        self.assertNotIn('secret-path',e.exception.read().decode())
        self.assertEqual(self.sources.rows,[])
        self.assertEqual(server.channels,[])
