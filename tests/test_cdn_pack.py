import subprocess
import tempfile,unittest
from unittest.mock import patch
from cdn_pack import CDNPacker

def item(n,br=False):
 return {'name':str(n)+'.ts','duration':2.002,'break':br,'key':None,'init':None,'files':[str(n)+'.ts'],'tags':('#EXTINF:2.002,',),'download_seconds':.1}

class PackerTests(unittest.TestCase):
 def test_three_short_segments_become_one(self):
  with tempfile.TemporaryDirectory() as root:
   p=CDNPacker(root)
   def flush():
    ids=[i['name'] for i in p.waiting];p.waiting=[];return ids
   with patch.object(p,'flush',side_effect=flush):
    self.assertEqual(p.push(item(0)),[])
    self.assertEqual(p.push(item(1)),[])
    self.assertEqual(p.push(item(2)),[['0.ts','1.ts','2.ts']])
 def test_discontinuity_never_mixes_timestamps(self):
  with tempfile.TemporaryDirectory() as root:
   p=CDNPacker(root)
   def flush():
    ids=[i['name'] for i in p.waiting];p.waiting=[];return ids
   with patch.object(p,'flush',side_effect=flush):
    p.push(item(0));self.assertEqual(p.push(item(1,True)),[['0.ts']])
    self.assertTrue(p.waiting[0]['break'])

 def test_timeout_preserves_all_originals_and_recovers_packaging(self):
  with tempfile.TemporaryDirectory() as root:
   p = CDNPacker(root)
   with patch('cdn_pack.time.monotonic', return_value=100), patch.object(
       p, 'flush', side_effect=subprocess.TimeoutExpired('ffmpeg', 15)) as remux:
    self.assertEqual(p.push(item(0)), [])
    self.assertEqual(p.push(item(1)), [])
    direct = p.push(item(2))
    direct.extend(p.push(item(3)))
    self.assertEqual([seg['name'] for seg in direct], ['0.ts', '1.ts', '2.ts', '3.ts'])
    self.assertEqual([seg['break'] for seg in direct], [True, False, False, False])
    self.assertEqual(p.waiting, [])
    remux.assert_called_once()
   with patch('cdn_pack.time.monotonic', return_value=161), patch.object(p, 'flush', return_value=item(6)):
    self.assertEqual(p.push(item(4)), [])
    self.assertEqual(p.push(item(5)), [])
    self.assertTrue(p.push(item(6))[0]['break'])
    self.assertEqual(p.direct_until, 0)

 def test_timeout_on_discontinuity_keeps_both_groups_in_order(self):
  with tempfile.TemporaryDirectory() as root:
   p = CDNPacker(root)
   self.assertEqual(p.push(item(0)), [])
   with patch.object(p, 'flush', side_effect=subprocess.TimeoutExpired('ffmpeg', 15)):
    result = p.push(item(1, True))
   self.assertEqual([seg['name'] for seg in result], ['0.ts', '1.ts'])
   self.assertTrue(all(seg['break'] for seg in result))
   self.assertEqual(p.waiting, [])

 def test_real_segments_join_without_transport_corruption(self):
  import pathlib,subprocess,json,shutil
  if not shutil.which('ffmpeg'):self.skipTest('FFmpeg required')
  with tempfile.TemporaryDirectory() as root:
   path=pathlib.Path(root)
   subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i',
       'testsrc2=size=128x72:rate=10','-t','18','-c:v','libx264','-threads','1',
       '-preset','ultrafast','-g','20','-sc_threshold','0','-f','segment',
       '-segment_time','2',str(path/'%d.ts')],check=True,capture_output=True,timeout=30)
   p=CDNPacker(path);out=[]
   for i in range(9):out+=p.push(item(i))
   self.assertEqual(len(out),3)
   joined=path/'joined.ts';joined.write_bytes(b''.join((path/i['name']).read_bytes() for i in out))
   result=subprocess.run(['ffmpeg','-nostdin','-v','warning','-i',str(joined),
       '-c','copy','-f','null','-'],capture_output=True,text=True,timeout=20)
   self.assertEqual(result.returncode,0)
   self.assertNotIn('corrupt',result.stderr.lower())
   self.assertNotIn('non-monoton',result.stderr.lower())
