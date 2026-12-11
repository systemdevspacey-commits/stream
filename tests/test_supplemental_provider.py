import tempfile,json,pathlib,unittest
from unittest.mock import Mock
from supplemental_provider import Sources,PublicTV

class SupplementalTests(unittest.TestCase):
 def test_sync_keeps_both_sources_without_exposing_origin_url(self):
  with tempfile.TemporaryDirectory() as d:
   file=pathlib.Path(d)/'sources.json'
   row={'id':'public-tv-test','title':'TV Vitória','genre':'TV Online','source_url':'https://example.test/live.m3u8'}
   file.write_text(json.dumps([row]));primary=Mock(max_channels=3)
   primary.channels.return_value=[{'id':'xtream-live-1','title':'Rural','genre':'TV'}]
   sources=Sources(primary,file);rows=sources.channels()
   self.assertEqual(len(rows),2);self.assertNotIn('source_url',rows[1])
   self.assertIs(sources.for_channel(rows[0]),primary)
   public=sources.for_channel(rows[1]);self.assertIsInstance(public,PublicTV)
   self.assertEqual(public.resolve(rows[1]['id']),row['source_url'])
   self.assertIsNot(public.opener,primary.opener)
 def test_empty_supplement_does_not_change_primary_catalog(self):
  with tempfile.TemporaryDirectory() as d:
   primary=Mock(max_channels=3);primary.channels.return_value=[]
   self.assertEqual(Sources(primary,pathlib.Path(d)/'missing').channels(),[])

 def test_public_source_does_not_consume_subscription_slots(self):
  import server
  from unittest.mock import patch
  rows=[{'id':'xtream-live-'+str(i),'key':str(i)} for i in range(3)]
  public={'id':'public-tv-a','key':'a'}
  with patch.object(server,'channels',rows+[public]),patch.object(server,'streams',{str(i):Mock() for i in range(3)}),patch.object(server,'provider',Mock(max_channels=3)):
   self.assertFalse(server.can_start({'id':'xtream-live-4'}))
   self.assertTrue(server.can_start(public))

 def test_ipv4_transport_is_scoped_and_preserves_tls_hostname(self):
  from supplemental_provider import PublicHTTPS, ipv4_connection
  from unittest.mock import patch
  import urllib.request
  handler=PublicHTTPS()
  def opened(factory, request, **kwargs):
   return factory(request.host, context=kwargs.get('context'))
  with patch.object(handler,'do_open',side_effect=opened):
   selected=handler.https_open(urllib.request.Request('https://cdn.live.br1.jmvstream.com/live'))
   other=handler.https_open(urllib.request.Request('https://example.org/live'))
  self.assertEqual(selected.host,'cdn.live.br1.jmvstream.com')
  self.assertIs(selected._create_connection,ipv4_connection)
  self.assertIsNot(other._create_connection,ipv4_connection)
  self.assertTrue(selected._context.check_hostname)
