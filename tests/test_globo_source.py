import json,tempfile,pathlib,unittest
from unittest.mock import Mock, patch
from globo_source import GloboLive, GloboMedia
from supplemental_provider import Sources

class GloboTests(unittest.TestCase):
 def setUp(self):
  self.row={'id':'public-tv-g1-12395240','title':'Gazeta — G1','genre':'Telejornal','globo_video_id':'12395240'}
  self.p=GloboLive([self.row]);self.p.opener=Mock()
  self.data={'metadata':{'kind':'live','subscriber_only':False,'encrypted':False},'resource':{'drm_protection_enabled':False},'sources':[{'url':'https://media.example/session-a/index.m3u8'},{'url':'https://media.example/session-b/index.m3u8'}]}
  self.response=Mock();self.response.read.side_effect=lambda n:json.dumps(self.data).encode()
  self.p.opener.open.return_value.__enter__=Mock(return_value=self.response)
  self.p.opener.open.return_value.__exit__=Mock(return_value=False)
 def test_cdn_retry_then_session_renewal_without_subscription_credentials(self):
  self.assertIn('session-a',self.p.resolve(self.row['id']))
  self.assertIn('session-b',self.p.resolve(self.row['id']))
  self.data['sources']=[{'url':'https://media.example/fresh/index.m3u8'}]
  self.assertIn('/fresh/',self.p.resolve(self.row['id']))
  self.assertEqual(self.p.opener.open.call_count,2)
  request=self.p.opener.open.call_args.args[0];payload=json.loads(request.data)
  self.assertEqual(payload['video_id'],'12395240')
  self.assertNotIn('Authorization',payload)
  self.assertIsNone(request.get_header('Authorization'))
 def test_rejects_drm_subscription_recording_and_missing_hls(self):
  for kind in ['drm','subscription','recording','no_hls']:
   with self.subTest(kind=kind):
    data=json.loads(json.dumps(self.data))
    if kind=='drm':data['resource']['drm_protection_enabled']=True
    if kind=='subscription':data['metadata']['subscriber_only']=True
    if kind=='recording':data['metadata']['kind']='video'
    if kind=='no_hls':data['sources']=[{'url':'https://example.test/video.mpd'}]
    self.response.read.side_effect=lambda n:json.dumps(data).encode()
    with self.assertRaises(ValueError):self.p.resolve(self.row['id'])
 def test_g1_routing_and_private_metadata_survive_reload(self):
  with tempfile.TemporaryDirectory() as d:
   path=pathlib.Path(d)/'sources.json';path.write_text(json.dumps([self.row]));primary=Mock();primary.channels.return_value=[]
   sources=Sources(primary,path)
   self.assertIsInstance(sources.for_channel(self.row),GloboLive)
   rows=sources.channels();self.assertEqual(rows[0]['id'],self.row['id'])
   self.assertNotIn('globo_video_id',rows[0]);self.assertNotIn('sources',rows[0])
   self.assertIsInstance(sources.for_channel(rows[0]),GloboLive)


class GloboMediaTests(unittest.TestCase):
 def response(self, body=b'media', length=None):
  response=Mock(status=200,headers={'Content-Length':str(len(body) if length is None else length)})
  response.read1.side_effect=[body,b'']
  return response

 def test_reuses_connection_for_complete_media_and_preserves_bytes(self):
  media=GloboMedia();conn=Mock()
  conn.getresponse.side_effect=[self.response(),self.response(b'next')]
  with patch('globo_source.http.client.HTTPSConnection',return_value=conn) as factory:
   self.assertEqual(media.fetch('https://cdn.example/one.ts')[0],b'media')
   self.assertEqual(media.fetch('https://cdn.example/two.ts')[0],b'next')
  factory.assert_called_once()
  conn.close.assert_not_called()

 def test_reconnects_after_truncated_media_without_returning_partial_bytes(self):
  media=GloboMedia();broken=Mock();fresh=Mock()
  broken.getresponse.return_value=self.response(b'partial',20)
  fresh.getresponse.return_value=self.response(b'complete')
  with patch('globo_source.http.client.HTTPSConnection',side_effect=[broken,fresh]):
   self.assertEqual(media.fetch('https://cdn.example/one.ts')[0],b'complete')
  broken.close.assert_called_once()

 def test_slow_trickle_cannot_keep_a_download_alive_indefinitely(self):
  media=GloboMedia();connections=[Mock(),Mock()]
  for c in connections:c.getresponse.return_value=self.response()
  with patch('globo_source.http.client.HTTPSConnection',side_effect=connections),patch(
      'globo_source.time.monotonic',side_effect=[0,0,13,20,20,33]):
   with self.assertRaises(TimeoutError):media.fetch('https://cdn.example/one.ts')
  for c in connections:c.close.assert_called_once()

 def test_http_errors_are_returned_for_source_renewal_without_transport_retry(self):
  import urllib.error
  media=GloboMedia();conn=Mock();conn.getresponse.return_value=Mock(status=403)
  with patch('globo_source.http.client.HTTPSConnection',return_value=conn) as factory:
   with self.assertRaises(urllib.error.HTTPError):media.fetch('https://cdn.example/one.ts')
  factory.assert_called_once();conn.close.assert_called_once()

 def test_redirect_uses_final_url_and_closes_previous_host(self):
  media=GloboMedia();old=Mock();new=Mock()
  old.getresponse.return_value=Mock(status=302,headers={'Location':'https://next.example/live/index.m3u8'})
  new.getresponse.return_value=self.response(b'#EXTM3U')
  with patch('globo_source.http.client.HTTPSConnection',side_effect=[old,new]):
   self.assertEqual(media.fetch('https://cdn.example/index.m3u8'),
       (b'#EXTM3U','https://next.example/live/index.m3u8'))
  old.close.assert_called_once()
  self.assertEqual(new.request.call_args.args[:2],('GET','/live/index.m3u8'))

 def test_ipv4_is_scoped_to_globo_media_and_tls_remains_verified(self):
  import urllib.parse,ssl
  from supplemental_provider import ipv4_connection
  media=GloboMedia()
  for host,selected in [('live.example.video.globo.com',True),('cdn.example',False)]:
   conn=media.connection(urllib.parse.urlsplit('https://'+host+'/live'))
   self.assertEqual(conn.host,host)
   self.assertEqual(conn._create_connection is ipv4_connection,selected)
   self.assertTrue(conn._context.check_hostname)
   self.assertEqual(conn._context.verify_mode,ssl.CERT_REQUIRED)
  media.close()
