import os
import unittest
from unittest.mock import Mock, patch
from xtream_provider import Xtream


class XtreamTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {'IPTV_BASE_URL':'http://example.test',
            'IPTV_USERNAME':'test', 'IPTV_PASSWORD':'test/pass', 'IPTV_UPSTREAM_IP':''})
        env.start();self.addCleanup(env.stop)
        self.provider = Xtream()

    def test_imports_only_tv_and_24h_without_vod_or_radio(self):
        p=self.provider
        p.call=Mock(side_effect=[{'user_info':{'auth':1,'status':'Active','max_connections':'3'}},
            [{'category_id':1,'category_name':'TV aberta'},
             {'category_id':2,'category_name':'Canais 24H'},
             {'category_id':3,'category_name':'Rádios'},
             {'category_id':4,'category_name':'Adultos'}],
            [{'stream_id':i,'name':name,'stream_type':kind,'category_id':cat}
             for i,name,kind,cat in [(1,'Gazeta','live',1),(2,'24h','live',2),
               (3,'Filme','movie',1),(4,'Série','series',1),(5,'FM','live',3),
               (6,'Canal adulto','live',4)]]])
        self.assertEqual([x['title'] for x in p.channels()], ['Gazeta','24h'])
        self.assertEqual([c.args for c in p.call.call_args_list],
            [(),('get_live_categories',),('get_live_streams',)])
        self.assertEqual(p.max_channels,3)

    def test_rejects_non_tv_identifier_and_encodes_credentials(self):
        self.assertEqual(self.provider.resolve('xtream-live-10'),
            'http://example.test/test/test%2Fpass/10.m3u8')
        for value in ['movie-10','series-10','xtream-live-../10']:
            with self.assertRaises(ValueError):self.provider.resolve(value)

    def test_nginx_page_is_not_an_api(self):
        self.provider.fetch=Mock(return_value=b'<html>Welcome to nginx!</html>')
        with self.assertRaisesRegex(ValueError,'API IPTV'):self.provider.call()

    def test_inactive_account_does_not_request_catalog(self):
        self.provider.call=Mock(return_value={'user_info':{'auth':0}})
        with self.assertRaises(ValueError):self.provider.channels()
        self.provider.call.assert_called_once_with()

    def test_redirected_playlist_resolves_segments_on_final_host(self):
        import tempfile
        from relay import Relay
        from hls import parse_media
        self.provider._fetch=Mock(return_value=(
            b'#EXTM3U\n#EXTINF:5,\nsegment.ts\n', 'http://cdn.example.test/session/index.m3u8'))
        with tempfile.TemporaryDirectory() as root:
            worker=Relay({'key':'test'}, root, self.provider, autostart=False)
            data, url=worker.read_playlist('http://example.test/channel.m3u8')
            self.assertEqual(parse_media(data,url).segments[0].uri,
                             'http://cdn.example.test/session/segment.ts')

class RequestGateTests(unittest.TestCase):
    def test_waiting_requests_are_not_overtaken(self):
        import threading,time
        from xtream_provider import RequestGate
        gate=RequestGate(1,timeout=5);order=[];threads=[]
        def work(i):
            with gate:order.append(i)
        with gate:
            for i in range(5):
                t=threading.Thread(target=work,args=(i,));t.start();threads.append(t)
                deadline=time.monotonic()+2
                while time.monotonic()<deadline:
                    with gate.condition:
                        if len(gate.waiters)==i+1:break
                    time.sleep(.005)
                else:self.fail('Request did not enter admission queue')
        for t in threads:t.join(timeout=3)
        self.assertEqual(order,list(range(5)))
        self.assertTrue(all(not t.is_alive() for t in threads))

    def test_expired_waiter_does_not_leak_capacity_or_block_next_request(self):
        from xtream_provider import RequestGate
        gate=RequestGate(1,timeout=.02)
        with gate:
            with self.assertRaises(TimeoutError):
                with gate:pass
        with gate:self.assertEqual(gate.available,0)
        self.assertEqual(gate.available,1)
