"""Original WorkTV player in an isolated display and audio sink per channel."""
import os
import pathlib
import secrets
import subprocess
import time
import tempfile
import shutil


class BrowserSource:
    width, height, fps = 854, 480, 20

    def __init__(self, provider, channel, root, stop_event):
        self.provider, self.channel = provider, channel
        self.root = pathlib.Path(root)
        self.stop_event = stop_event
        self.processes = []
        self.browser = self.playwright = None
        self.runtime = None
        self.frames = -1
        self.last_frame_at = time.monotonic()
        self.recoveries = 0
        self.http_errors = []

    def start(self):
        from playwright.sync_api import sync_playwright
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.runtime = pathlib.Path(tempfile.mkdtemp(prefix='restreem-player-'))
        self.env = dict(os.environ)
        self.env['HOME'] = str(self.root)
        self.env['XDG_RUNTIME_DIR'] = str(self.runtime)
        self.env['PULSE_RUNTIME_PATH'] = str(self.runtime / 'pulse')
        self.env['PULSE_SERVER'] = 'unix:' + str(self.runtime / 'audio.socket')
        self.env['PULSE_SINK'] = 'capture'
        self.env['PLAYWRIGHT_BROWSERS_PATH'] = str(pathlib.Path(__file__).parent / 'browsers')
        self.spawn(['pulseaudio', '-n', '--daemonize=no', '--exit-idle-time=-1',
                    '--use-pid-file=no', '--log-target=stderr',
                    '--load=module-null-sink sink_name=capture rate=48000 channels=2',
                    '--load=module-native-protocol-unix socket=' + str(self.runtime / 'audio.socket') + ' auth-anonymous=1'])
        self.display = ':' + str(100 + secrets.randbelow(20000))
        self.spawn(['Xvfb', self.display, '-screen', '0',
                    f'{self.width}x{self.height + 128}x24', '-nolisten', 'tcp', '-ac', '-noreset'])
        self.env['DISPLAY'] = self.display
        accessible = False
        for _ in range(20):
            probe = subprocess.run(['xdpyinfo', '-display', self.display], env=self.env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
            if probe.returncode == 0:
                accessible = True
                break
            if self.stop_event.wait(.25):
                break
        if not accessible:
            raise RuntimeError('Tela virtual não está acessível')
        for _ in range(100):
            if (self.runtime / 'audio.socket').exists():
                break
            if self.stop_event.wait(.1):
                raise RuntimeError('Captura cancelada')
        else:
            raise RuntimeError('Áudio virtual não iniciou')
        self.playwright = sync_playwright().start()
        executables = sorted(pathlib.Path(self.env['PLAYWRIGHT_BROWSERS_PATH']).glob('chromium-*/chrome-linux*/chrome'))
        if not executables:
            raise RuntimeError('Chromium não instalado no projeto')
        self.browser = self.playwright.chromium.launch(headless=False, env=self.env,
            executable_path=str(executables[-1]),
            args=['--autoplay-policy=no-user-gesture-required',
                  '--disable-gpu', '--disable-gpu-compositing',
                  '--disable-features=Translate,TranslateUI', '--lang=pt-BR',
                  '--disable-dev-shm-usage', '--no-default-browser-check',
                  '--window-position=0,0', f'--window-size={self.width},{self.height + 87}'])
        self.context = self.browser.new_context(locale='pt-BR', viewport={'width': self.width, 'height': self.height},
                                                screen={'width': self.width, 'height': self.height})
        response = self.context.request.post('https://worktv.com.br/api/auth/login',
            data={'email': os.environ['WORKTV_EMAIL'], 'password': os.environ['WORKTV_PASSWORD']},
            headers={'X-Requested-With': 'VYRA', 'Origin': 'https://worktv.com.br'}, timeout=30000)
        if not response.ok:
            raise RuntimeError('Login do navegador recusado pela WorkTV: HTTP ' + str(response.status))
        auth = response.json()
        if auth.get('mfa_required') or auth.get('first_access_required'):
            raise RuntimeError('A WorkTV exige autenticação adicional')
        self.page = self.context.new_page()
        self.page.on('response', lambda response: self.http_errors.append(response.status) if response.status >= 400 else None)
        self.page.set_default_timeout(20000)
        self.page.goto('https://worktv.com.br/tv', wait_until='domcontentloaded', timeout=60000)
        deadline = time.monotonic() + 60
        while not self.page.evaluate("() => typeof play === 'function' && typeof state !== 'undefined' && !!state.user && !!document.querySelector('#app main')"):
            if self.stop_event.is_set() or time.monotonic() > deadline:
                raise RuntimeError('A sessão não ficou disponível no player original')
            self.page.wait_for_timeout(1000)
        self.open_player()
        self.offset = self.page.evaluate('() => ({x: window.screenX, y: window.screenY + window.outerHeight - window.innerHeight})')
        deadline = time.monotonic() + 90
        initial = None
        while time.monotonic() < deadline:
            if self.stop_event.is_set():
                raise RuntimeError('Captura cancelada')
            state = self.sample()
            if state and state['frames'] > 0:
                if initial is None:
                    initial = state['frames']
                if state['frames'] > initial + 10 and state['ready'] >= 2:
                    self.frames = state['frames']
                    self.last_frame_at = time.monotonic()
                    self.configure_region()
                    self.page.screenshot(path=str(self.root / 'started.png'))
                    return
            self.page.wait_for_timeout(1000)
        raise RuntimeError('Player original não iniciou vídeo em 90 segundos')

    def spawn(self, args, **kwargs):
        with (self.root / (pathlib.Path(args[0]).name + '.log')).open('w') as log:
            process = subprocess.Popen(args, env=self.env, stdout=subprocess.DEVNULL,
                                       stderr=log, **kwargs)
        self.processes.append(process)
        return process

    def open_player(self):
        self.page.evaluate('''(id) => Promise.race([
            play(id), new Promise((_, reject) => setTimeout(() => reject(new Error('Tempo de abertura excedido')), 30000))
        ])''', self.channel)
        self.page.wait_for_selector('#video-player', state='attached', timeout=30000)
        self.page.evaluate('''() => {
            const v = document.querySelector('#video-player');
            v.muted = false; v.volume = 1; v.controls = false;
            v.play().catch(() => {});
        }''')
        self.page.mouse.move(0, 0)

    def configure_region(self):
        self.page.locator('#video-player').scroll_into_view_if_needed()
        box = self.page.locator('#video-player').bounding_box()
        if not box:
            raise RuntimeError('Área de vídeo não encontrada')
        x, y = max(0, int(box['x'])), max(0, int(box['y']))
        self.capture_width = int(min(box['width'], self.width - x)) // 2 * 2
        self.capture_height = int(min(box['height'], self.height - y)) // 2 * 2
        if min(self.capture_width, self.capture_height) < 100:
            raise RuntimeError('Área de vídeo insuficiente para captura')
        self.offset['x'] += x
        self.offset['y'] += y

    def sample(self):
        return self.page.evaluate('''() => {
            const v = document.querySelector('#video-player');
            if (!v) return null;
            const quality = v.getVideoPlaybackQuality();
            return {frames: quality.totalVideoFrames - quality.droppedVideoFrames,
                    time: v.currentTime, ready: v.readyState, paused: v.paused,
                    error: v.error?.code || null};
        }''')

    def poll(self):
        state = self.sample()
        if state and state['frames'] > 0 and state['frames'] != self.frames:
            self.frames = state['frames']
            self.last_frame_at = time.monotonic()
        stalled = time.monotonic() - self.last_frame_at
        if stalled > 20:
            self.recoveries += 1
            self.open_player()
            self.frames = -1
            self.last_frame_at = time.monotonic()
            return False
        return bool(state and state['ready'] >= 2 and stalled < 8)

    def inputs(self):
        return ['-thread_queue_size', '512', '-f', 'x11grab', '-draw_mouse', '0',
                '-video_size', f'{self.capture_width}x{self.capture_height}', '-framerate', str(self.fps),
                '-i', self.display + f".0+{self.offset['x']},{self.offset['y']}", '-thread_queue_size', '512',
                '-f', 'pulse', '-server', self.env['PULSE_SERVER'], '-i', 'capture.monitor']

    def stop(self):
        if self.browser:
            try:
                self.browser.close()
            except Exception:
                pass
        if self.playwright:
            self.playwright.stop()
        for process in reversed(self.processes):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        if self.runtime:
            shutil.rmtree(self.runtime, ignore_errors=True)
