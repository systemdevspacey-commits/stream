import pathlib
import subprocess
import threading
import time
import uuid
import shutil
import os
from collections import deque
from source_buffer import SourceBuffer
from browser_source import BrowserSource


class Stream:
    def __init__(self, channel, root, provider):
        self.channel, self.provider = channel, provider
        self.root = pathlib.Path(root) / channel['key']
        self.root.mkdir(parents=True, exist_ok=True)
        self.stop_event = threading.Event()
        self.process = None
        self.status, self.retries = 'iniciando', 0
        self.last_error = None
        self.last_segment_at = None
        self.speed = None
        self.diagnostics = deque(maxlen=12)
        self.mode = os.environ.get('CAPTURE_MODE', 'hls')
        self.player_recoveries = 0
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        delay = 2
        while not self.stop_event.is_set():
            source = None
            try:
                self.status = 'conectando'
                run = uuid.uuid4().hex
                if self.mode == 'browser':
                    source = BrowserSource(self.provider, self.channel['id'], self.root / ('browser-' + run), self.stop_event)
                    source.start()
                    input_args = source.inputs()
                    encode_args = ['-map', '0:v:0', '-map', '1:a:0',
                        '-vf', 'scale=854:480:force_original_aspect_ratio=decrease,pad=854:480:(ow-iw)/2:(oh-ih)/2',
                        '-c:v', 'libx264', '-preset', 'ultrafast', '-crf', '23', '-threads', '1',
                        '-pix_fmt', 'yuv420p', '-g', str(source.fps * 4),
                        '-keyint_min', str(source.fps * 4), '-sc_threshold', '0',
                        '-c:a', 'aac', '-b:a', '128k', '-ar', '48000',
                        '-af', 'aresample=async=1000:first_pts=0']
                else:
                    source = SourceBuffer(self.provider, self.channel['id'], self.root / ('source-' + run))
                    deadline = time.monotonic() + 60
                    while not source.ready.wait(1):
                        if self.stop_event.is_set() or time.monotonic() > deadline:
                            raise RuntimeError('Não foi possível formar o buffer da origem')
                    input_args = ['-protocol_whitelist', 'file,http,tcp,crypto,data', '-allowed_extensions', 'ALL',
                        '-live_start_index', '-6', '-fflags', '+genpts+discardcorrupt', '-dts_delta_threshold', '2',
                        '-i', source.url]
                    encode_args = ['-map', '0:v:0?', '-map', '0:a:0?', '-c', 'copy',
                        '-bsf:v', "setts=dts='N*if(gt(DURATION,0),DURATION,1/(30*TB))':pts='N*if(gt(DURATION,0),DURATION,1/(30*TB))+(PTS-DTS)'",
                        '-bsf:a', "setts=ts='N*if(gt(DURATION,0),DURATION,1024/(SR*TB))'"]
                self.process = subprocess.Popen([
                    'ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error',
                    '-progress', 'pipe:1', '-stats_period', '5',
                    *input_args, *encode_args,
                    '-f', 'hls', '-hls_time', '4', '-hls_list_size', '12',
                    '-hls_delete_threshold', '45', '-hls_start_number_source', 'epoch',
                    '-hls_flags', 'delete_segments+append_list+discont_start+omit_endlist+temp_file',
                    '-hls_segment_filename', str(self.root / (run + '-%09d.ts')),
                    str(self.root / 'index.m3u8')], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                threading.Thread(target=self.read_progress, args=(self.process,), daemon=True).start()
                threading.Thread(target=self.read_errors, args=(self.process,), daemon=True).start()
                started = time.time()
                while not self.stop_event.wait(2):
                    playlist = self.root / 'index.m3u8'
                    modified = playlist.stat().st_mtime if playlist.exists() else started
                    if self.process.poll() is not None:
                        raise RuntimeError('FFmpeg encerrou a captura')
                    if time.time() - max(modified, started) > 35:
                        raise RuntimeError('Sem novos segmentos por 35 segundos')
                    playlist_text = playlist.read_text() if playlist.exists() else ''
                    buffered = sum(line.startswith(run + '-') for line in playlist_text.splitlines()) >= 3
                    self.status = 'ao vivo' if buffered and modified >= started else 'iniciando'
                    if self.mode == 'browser':
                        if not source.poll():
                            self.status = 'recuperando player'
                        self.player_recoveries = source.recoveries
                    if self.status == 'ao vivo':
                        self.last_segment_at = modified
                        self.last_error = None
                    if time.time() - started > 60:
                        delay = 2
                    referenced = set(playlist.read_text().splitlines()) if playlist.exists() else set()
                    for segment in self.root.glob('*.ts'):
                        if segment.name not in referenced and time.time() - segment.stat().st_mtime > 300:
                            segment.unlink(missing_ok=True)
            except Exception as error:
                self.status = 'reconectando'
                self.retries += 1
                code = getattr(error, 'code', None)
                self.last_error = f'Origem respondeu HTTP {code}' if code else (
                    str(error) if isinstance(error, RuntimeError) else type(error).__name__)
            finally:
                if self.process and self.process.poll() is None:
                    self.process.terminate()
                    try:
                        self.process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        self.process.kill()
                        self.process.wait()
                if source:
                    source.stop()
                    if self.mode == 'browser' or not source.thread.is_alive():
                        shutil.rmtree(source.root)
            if self.stop_event.wait(delay):
                break
            delay = min(delay * 2, 60)
        self.status = 'parado'

    def read_progress(self, process):
        for line in process.stdout:
            key, _, value = line.strip().partition('=')
            if key == 'speed':
                self.speed = value
        process.stdout.close()

    def read_errors(self, process):
        for line in process.stderr:
            self.diagnostics.append(line.strip()[:500])
        process.stderr.close()

    def stop(self):
        self.stop_event.set()
        self.thread.join(timeout=40)
