"""Opt-in browser test: real HLS playback, 45-second outage, automatic return."""
import json, os, pathlib, subprocess, sys, tempfile, threading, time
from unittest.mock import Mock
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import server
from playwright.sync_api import sync_playwright

with tempfile.TemporaryDirectory(prefix='restreem-watch-test-') as directory:
    root = pathlib.Path(directory)
    key = 'a'*32
    hls = root/'hls'/key
    hls.mkdir(parents=True)
    subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i',
        'testsrc2=size=160x90:rate=10',
        '-t','240','-c:v','libx264','-threads','1','-preset','ultrafast','-g','20','-sc_threshold','0',
        '-an','-f','hls','-hls_time','2','-hls_list_size','0',
        '-hls_segment_filename',str(hls/('b'*32+'-%09d.ts')),str(root/'fixture.m3u8')],check=True,timeout=90)
    source=(root/'fixture.m3u8').read_text().splitlines()
    entries=[(source[i], source[i+1]) for i in range(len(source)-1) if source[i].startswith('#EXTINF:')]
    server.DATA=root
    server.channels=[{'key':key}]
    server.streams={key:Mock(status='ao vivo')}
    outage=threading.Event();stop=threading.Event()
    class TestHandler(server.Handler):
        def live(self):
            if outage.is_set(): return self.reply(503, {'error':'Simulated source outage'})
            return super().live()
    http=server.ThreadingHTTPServer(('127.0.0.1',0),TestHandler)
    threading.Thread(target=http.serve_forever,daemon=True).start()
    began=time.monotonic()
    def publish():
        while not stop.is_set():
            end=min(len(entries),22+int((time.monotonic()-began)/2))
            start=max(0,end-18)
            lines=['#EXTM3U','#EXT-X-VERSION:3','#EXT-X-TARGETDURATION:2',f'#EXT-X-MEDIA-SEQUENCE:{start}']
            for pair in entries[start:end]:lines.extend(pair)
            tmp=hls/'index.tmp';tmp.write_text('\n'.join(lines)+'\n');tmp.replace(hls/'index.m3u8')
            stop.wait(.5)
    threading.Thread(target=publish,daemon=True).start()
    try:
        with sync_playwright() as p:
            exe=next((ROOT/'browsers').glob('chromium-*/chrome-linux*/chrome'))
            browser=p.chromium.launch(executable_path=str(exe),headless=True,args=['--autoplay-policy=no-user-gesture-required','--disable-dev-shm-usage'])
            page=browser.new_page()
            errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
            page.goto(f'http://127.0.0.1:{http.server_port}/watch/{key}')
            def sample():return page.evaluate('''() => {const v=document.querySelector('video');return {time:v.currentTime,frames:v.getVideoPlaybackQuality().totalVideoFrames,ready:v.readyState,paused:v.paused,...window.playerDiagnostics}}''')
            page.wait_for_function("document.querySelector('video').readyState>=2 && document.querySelector('video').getVideoPlaybackQuality().totalVideoFrames>0",timeout=45000)
            initial=sample()
            for _ in range(18):
                page.wait_for_timeout(10000);print('playing',json.dumps(sample()),flush=True)
                if sample()['time'] - initial['time'] > 60: break
            before=sample()
            assert before['time']-initial['time']>58,(initial,before)
            outage.set();print('outage_started',flush=True)
            for _ in range(3):
                page.wait_for_timeout(15000);print('outage',json.dumps(sample()),flush=True)
            outage.clear();print('origin_restored',flush=True)
            page.wait_for_function("document.querySelector('video').readyState>=2 && !document.querySelector('video').paused",timeout=60000)
            after=sample();page.wait_for_function('document.querySelector("video").currentTime > '+str(after['time']+3), timeout=30000);resumed=sample()
            assert resumed['time']>after['time']+3,(after,resumed)
            assert resumed['recoveries']>0,resumed
            assert not errors,errors
            page.evaluate("document.querySelector('video').pause()")
            count=sample()['recoveries'];page.wait_for_timeout(17000)
            assert sample()['paused'] and sample()['recoveries']==count,'Intentional pause was overridden'
            print('PASS: >58s playback, automatic recovery after 45s outage, intentional pause respected',flush=True)
            browser.close()
    finally:
        stop.set();http.shutdown();http.server_close()
