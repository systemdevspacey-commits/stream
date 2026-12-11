import pathlib
import tempfile
import unittest
from unittest.mock import Mock, patch
from source_buffer import SourceBuffer


class SourceBufferTests(unittest.TestCase):
    def test_playlist_published_only_after_assets_available(self):
        origin = 'https://origin.example/live/index.m3u8'
        body = '#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXT-X-MEDIA-SEQUENCE:10\n#EXT-X-KEY:METHOD=AES-128,URI="key.bin"\n#EXTINF:4,\nsegment.ts\n'
        provider = Mock()
        provider.resolve.return_value = origin
        responses = {origin: body.encode(), 'https://origin.example/live/key.bin': b'0123456789abcdef',
                     'https://origin.example/live/segment.ts': b'segment-data'}
        with tempfile.TemporaryDirectory() as directory, patch.object(SourceBuffer, 'fetch', lambda self, url: responses[url]):
            buffer = SourceBuffer(provider, 'channel', directory)
            try:
                self.assertTrue(buffer.ready.wait(5))
                output = buffer.playlist.read_text()
                self.assertIn('#EXT-X-MEDIA-SEQUENCE:10', output)
                self.assertNotIn('https://', output)
                segment = next(x for x in output.splitlines() if x and not x.startswith('#'))
                self.assertEqual((pathlib.Path(directory)/segment).read_bytes(), b'segment-data')
                self.assertEqual(len(list(pathlib.Path(directory).glob('*.bin'))), 2)
            finally:
                buffer.stop()

    def test_missing_segment_does_not_publish(self):
        provider = Mock()
        provider.resolve.return_value = 'https://origin.example/index.m3u8'
        def fetch(self, url):
            if url.endswith('.m3u8'):
                return b'#EXTM3U\n#EXTINF:4,\nmissing.ts\n'
            raise OSError('unavailable')
        with tempfile.TemporaryDirectory() as directory, patch.object(SourceBuffer, 'fetch', fetch):
            buffer = SourceBuffer(provider, 'channel', directory)
            try:
                self.assertFalse(buffer.ready.wait(.3))
                self.assertFalse(buffer.playlist.exists())
            finally:
                buffer.stop()
