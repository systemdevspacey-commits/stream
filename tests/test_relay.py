import tempfile
import unittest
from unittest.mock import Mock
from hls import parse_media
from relay import Relay


def playlist(start=10):
    return parse_media('#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:'+str(start)+'\n'+''.join(
        '#EXTINF:5,\ns'+str(i)+'.ts\n' for i in range(start,start+5)), 'https://example.com/live/')


class RelayTests(unittest.TestCase):
    def test_order_buffer_and_missing_segment(self):
        with tempfile.TemporaryDirectory() as root:
            r=Relay({'key':'test'},root,Mock(),autostart=False,fetcher=lambda url:b'original')
            r.ingest(playlist(), 'https://example.com/live/')
            for seq in [11,12,13,14]:
                r.pending[seq].result=r.download(r.pending[seq])
            r.advance()
            self.assertFalse((r.root/'index.m3u8').exists())
            r.pending[10].result=r.download(r.pending[10])
            r.advance()
            self.assertEqual(r.segment_count,5)
            self.assertEqual(r.buffer_seconds,25)
            self.assertEqual(r.status,'ao vivo')
            for item in r.history:
                self.assertEqual((r.root/item['name']).read_bytes(),b'original')

    def test_renewed_source_keeps_public_sequence(self):
        with tempfile.TemporaryDirectory() as root:
            r=Relay({'key':'test'},root,Mock(),autostart=False,fetcher=lambda url:b'original')
            r.ingest(playlist(100),'https://example.com/old')
            for e in r.pending.values():e.result=r.download(e)
            r.advance();last=r.local_sequence
            r.ingest(playlist(0),'https://example.com/new')
            for e in r.pending.values():e.result=r.download(e)
            r.advance()
            self.assertEqual(r.local_sequence,last+5)
            self.assertTrue(list(r.history)[5]['break'])

    def test_aes_iv_uses_original_sequence(self):
        p=parse_media('#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:42\n#EXT-X-KEY:METHOD=AES-128,URI="key"\n#EXTINF:5,\ns.ts\n','https://example.com/')
        self.assertIn('IV=0x'+format(42,'032x'),p.segments[0].key)

    def test_origin_reset_with_same_playlist_url(self):
        with tempfile.TemporaryDirectory() as root:
            r=Relay({'key':'test'},root,Mock(),autostart=False,fetcher=lambda url:b'original')
            r.ingest(playlist(100),'https://example.com/live/')
            for e in r.pending.values():e.result=r.download(e)
            r.advance()
            r.ingest(playlist(0),'https://example.com/live/')
            self.assertEqual(r.expected,0)
            self.assertTrue(r.break_next)

    def test_restarted_origin_reusing_urls_downloads_new_bytes(self):
        with tempfile.TemporaryDirectory() as root:
            fetch = Mock(return_value=b'before restart')
            r = Relay({'key': 'test'}, root, Mock(), autostart=False, fetcher=fetch)
            url = 'https://example.com/live/'
            for start in (0, 5):
                r.ingest(playlist(start), url)
                for e in r.pending.values():
                    e.result = r.download(e)
                r.advance()
            old = list(r.history)[0]
            previous_sequence = r.local_sequence
            fetch.return_value = b'after restart'
            r.ingest(playlist(0), url)
            for e in r.pending.values():
                e.result = r.download(e)
            r.advance()
            new = list(r.history)[-5]
            self.assertTrue(new['break'])
            self.assertEqual(new['sequence'], previous_sequence)
            self.assertNotEqual(old['name'], new['name'])
            self.assertEqual((r.root / old['name']).read_bytes(), b'before restart')
            self.assertEqual((r.root / new['name']).read_bytes(), b'after restart')
            self.assertEqual(fetch.call_count, 15)

    def test_new_worker_does_not_reuse_previous_worker_cache(self):
        with tempfile.TemporaryDirectory() as root:
            for payload in (b'old worker', b'new worker'):
                r = Relay({'key': 'test'}, root, Mock(), autostart=False,
                          fetcher=lambda url: payload)
                r.ingest(playlist(), 'https://example.com/live/')
                for e in r.pending.values():
                    e.result = r.download(e)
                r.advance()
                self.assertEqual((r.root / r.history[-1]['name']).read_bytes(), payload)

    def test_new_worker_continues_the_recent_public_sequence_and_marks_the_restart(self):
        with tempfile.TemporaryDirectory() as root:
            first = Relay({'key':'test'}, root, Mock(), autostart=False, fetcher=lambda u:b'old')
            first.discontinuities_removed = 3
            first.break_next = True
            first.ingest(playlist(), 'https://example.com/live/')
            for entry in first.pending.values():
                entry.result = first.download(entry)
            first.advance()
            second = Relay({'key':'test'}, root, Mock(), autostart=False, fetcher=lambda u:b'new')
            self.assertEqual(second.local_sequence, first.history[-1]['sequence'] + 1)
            self.assertEqual(second.discontinuities_removed, 4)
            self.assertTrue(second.break_next)

    def test_expired_missing_segment_recovers_before_buffer_is_exhausted(self):
        import time
        with tempfile.TemporaryDirectory() as root:
            r=Relay({'key':'test'},root,Mock(),autostart=False,fetcher=lambda u:b'media')
            r.ingest(playlist(10),'https://example.com/live/')
            r.pending[10].first_seen=time.monotonic()-15
            r.pending[11].result=r.download(r.pending[11])
            r.advance()
            self.assertEqual(r.expected,10)  # Still advertised: retain normal retry window.
            r.ingest(playlist(11),'https://example.com/live/')
            r.pending[10].future=Mock()
            r.advance()
            self.assertEqual(r.expected,10)  # A slow in-flight transfer can still finish.
            r.pending[10].future=None
            r.advance()
            self.assertEqual(r.expected,12)
            self.assertEqual(r.gaps,1)
            self.assertTrue(r.history[0]['break'])
            self.assertTrue(r.diagnostics[-1]['expired'])

    def test_subscription_starts_near_live_edge_after_start_and_reset(self):
        class Subscription:
            initial_segments=3
            fetch_workers=2
        with tempfile.TemporaryDirectory() as root:
            r=Relay({'key':'test'},root,Subscription(),autostart=False,fetcher=lambda u:b'media')
            r.ingest(playlist(100),'https://example.com/live/')
            self.assertEqual(sorted(r.pending),[102,103,104])
            pool=Mock();r.collect(pool)
            self.assertEqual(pool.submit.call_count,2)
            r.ingest(playlist(0),'https://example.com/live/')
            self.assertEqual(sorted(r.pending),[2,3,4])
            self.assertEqual(r.expected,2)

    def test_fallback_with_higher_sequence_starts_new_epoch_and_keeps_public_link(self):
        with tempfile.TemporaryDirectory() as root:
            r=Relay({'key':'same-public-key','id':'hd','fallback_ids':['sd']},root,Mock(),autostart=False,fetcher=lambda u:b'media')
            r.ingest(playlist(10),'https://example.com/hd/','hd')
            for e in r.pending.values():e.result=r.download(e)
            r.advance();last=r.local_sequence
            self.assertTrue(r.rotate_source())
            self.assertEqual(r.source_ids[r.source_cursor],'sd')
            r.ingest(playlist(100),'https://example.com/sd/','sd')
            self.assertEqual(r.expected,100)
            self.assertTrue(r.break_next)
            for e in r.pending.values():e.result=r.download(e)
            r.advance()
            self.assertEqual(r.local_sequence,last+5)
            self.assertTrue(list(r.history)[5]['break'])
            self.assertEqual(r.root.name,'same-public-key')
            self.assertTrue(r.rotate_source())
            self.assertEqual(r.source_ids[r.source_cursor],'hd')

    def test_poll_uses_fallback_after_two_origin_failures(self):
        import urllib.error
        with tempfile.TemporaryDirectory() as root:
            p=Mock();p.resolve.side_effect=lambda identity:'https://example.com/'+identity
            r=Relay({'key':'test','id':'hd','fallback_ids':['sd']},root,p,autostart=False)
            def read(url):
                if url.endswith('/hd'):raise urllib.error.HTTPError(url,404,'missing',{},None)
                r.stop_event.set()
                return '#EXTM3U\n#EXTINF:5,\ns.ts\n',url
            r.read_playlist=read
            r.poll()
            self.assertEqual([c.args[0] for c in p.resolve.call_args_list],['hd','sd'])
            self.assertEqual(r.updates.get()[2],'sd')

    def test_stalled_media_rotates_even_if_playlist_keeps_advancing(self):
        import time
        with tempfile.TemporaryDirectory() as root:
            r=Relay({'key':'test','id':'hd','fallback_ids':['sd']},root,Mock(),autostart=False)
            r.source_switched_at=time.monotonic()-60
            r.last_segment_at=time.time()-60
            self.assertTrue(r.recover_stalled_source())
            self.assertEqual(r.source_cursor,1)
            self.assertTrue(r.refresh_event.is_set())
            self.assertFalse(r.recover_stalled_source())  # Allow the new source to form a buffer.
            r.source_switched_at=time.monotonic()-60
            r.last_segment_at=time.time()
            self.assertFalse(r.recover_stalled_source())

    def test_single_source_renews_session_after_stalled_media_without_repeated_refresh(self):
        import time
        with tempfile.TemporaryDirectory() as root:
            r=Relay({'key':'test','id':'g1'},root,Mock(),autostart=False)
            r.source_switched_at=time.monotonic()-60
            self.assertTrue(r.recover_stalled_source())
            self.assertTrue(r.refresh_event.is_set())
            self.assertEqual(r.diagnostics[-1]['stage'],'source-refresh')
            r.refresh_event.clear()
            self.assertFalse(r.recover_stalled_source())
            self.assertFalse(r.refresh_event.is_set())
            r.source_switched_at=time.monotonic()-60
            r.last_segment_at=time.time()
            self.assertFalse(r.recover_stalled_source())
