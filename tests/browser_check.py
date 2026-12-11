"""Manual integration check: original player, isolated screen and audio."""
import os
import pathlib
import sys
import threading
import time
import json
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from browser_source import BrowserSource
from provider import WorkTV

if __name__ == '__main__':
    source = BrowserSource(WorkTV(), 'iptv-channel-72061', ROOT / 'data/browser-test', threading.Event())
    capture = None
    try:
        source.start()
        print('Player original iniciado:', json.dumps(source.sample()), flush=True)
        source.page.screenshot(path=str(ROOT / 'data/browser-test/player.png'))
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-f', 'x11grab',
            '-video_size', f'{source.capture_width}x{source.capture_height}', '-i', source.display + f".0+{source.offset['x']},{source.offset['y']}",
            '-frames:v', '1', '-y', str(ROOT / 'data/browser-test/screen.png')], check=True, timeout=20)
        capture = subprocess.Popen(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error',
            *source.inputs(), '-map', '0:v:0', '-map', '1:a:0', '-c:v', 'libx264',
            '-preset', 'ultrafast', '-crf', '23', '-threads', '1', '-pix_fmt', 'yuv420p',
            '-c:a', 'aac', '-t', '60', '-y', str(ROOT / 'data/browser-test/capture.mp4')],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        for index in range(12):
            print(index, 'saudável', source.poll(), json.dumps(source.sample()), 'HTTP', source.http_errors[-5:], flush=True)
            source.page.wait_for_timeout(5000)
        try:
            capture.wait(timeout=20)
        except subprocess.TimeoutExpired:
            print('Captura não concluiu 60 segundos no prazo.', flush=True)
        print('Captura: retorno', capture.poll(), flush=True)
        if capture.poll() != 0:
            raise RuntimeError('Captura não acompanhou o tempo real')
        print('Testando recuperação após pausa forçada do player.', flush=True)
        source.page.evaluate("() => document.querySelector('#video-player').pause()")
        source.frames = source.sample()['frames']
        source.last_frame_at = time.monotonic() - 21
        source.poll()
        previous = source.sample()
        recovered = False
        for _ in range(45):
            source.page.wait_for_timeout(1000)
            state = source.sample()
            if state and state['ready'] >= 2 and state['frames'] > (previous or {}).get('frames', 0) + 10:
                recovered = True
                break
        if not recovered:
            raise RuntimeError('Player não se recuperou da pausa forçada')
        print('Recuperação do player confirmada.', flush=True)
    except Exception as error:
        print('Falha:', type(error).__name__, str(error)[:500], flush=True)
        print('HTTP do player:', source.http_errors[-10:], flush=True)
        if getattr(source, 'page', None):
            source.page.screenshot(path=str(ROOT / 'data/browser-test/error.png'))
        raise SystemExit(1)
    finally:
        if capture and capture.poll() is None:
            capture.terminate()
            try:
                capture.wait(timeout=5)
            except subprocess.TimeoutExpired:
                capture.kill()
                capture.wait()
        source.stop()
