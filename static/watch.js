(() => {
  'use strict';
  const video = document.getElementById('video');
  const status = document.getElementById('status');
  const key = location.pathname.split('/').pop();
  if (!/^[a-f0-9]{32}$/.test(key)) return;
  const source = '/live/' + key + '/index.m3u8';
  let hls, timer, probe, disposed = false, switching = false, wanted = true;
  let lastTime = -1, lastAdvance = performance.now(), recoveries = 0, failures = 0;
  let epoch = 0;
  const message = text => { status.textContent = text; };
  function detach() {
    switching = true;
    hls?.destroy(); hls = null;
    video.removeAttribute('src'); video.load();
  }
  function retry() {
    if (disposed || !wanted || timer) return;
    ++epoch;
    probe?.abort();
    detach();
    recoveries++;
    message('Sinal indisponível. Tentando reconectar automaticamente…');
    timer = setTimeout(() => { timer = null; connect(); }, Math.min(15000, 3000 + failures * 2000));
  }
  function play() {
    video.play().catch(error => {
      if (error.name === 'NotAllowedError') {
        wanted = false;
        message('Toque em Reproduzir para continuar.');
      }
    });
  }
  async function connect() {
    if (disposed || !wanted) return;
    const current = ++epoch;
    clearTimeout(timer); timer = null;
    probe?.abort();
    probe = new AbortController();
    const controller = probe;
    const timeout = setTimeout(() => controller.abort(), 10000);
    lastAdvance = performance.now();
    detach();
    message('Conectando ao canal…');
    try {
      // Do not create another decoder while the relay has no fresh playlist.
      const response = await fetch(source, {cache: 'no-store', signal: probe.signal});
      if (!response.ok) throw Error('unavailable');
      const playlist = await response.text();
      if (!playlist.startsWith('#EXTM3U')) throw Error('invalid playlist');
      if (disposed || current !== epoch || !wanted) return;
      lastTime = -1; lastAdvance = performance.now();
      if (window.Hls?.isSupported()) {
        hls = new Hls({lowLatencyMode: false, liveSyncDuration: 30,
          liveMaxLatencyDuration: 90, maxBufferLength: 45, maxMaxBufferLength: 90,
          backBufferLength: 15});
        hls.on(Hls.Events.ERROR, (_, data) => {
          if (current === epoch && data.fatal) { failures++; retry(); }
        });
        hls.on(Hls.Events.MANIFEST_PARSED, () => { if (current === epoch) play(); });
        hls.attachMedia(video);
        hls.loadSource(response.url);
      } else if (video.canPlayType('application/vnd.apple.mpegurl')) {
        video.src = response.url; video.load(); play();
      } else {
        wanted = false; message('Este navegador não suporta a reprodução deste canal.');
      }
    } catch (_) {
      if (!disposed && current === epoch) { failures++; retry(); }
    } finally { clearTimeout(timeout); }
  }
  video.addEventListener('playing', () => {
    switching = false; failures = 0; lastAdvance = performance.now();
    message('Ao vivo · ative o som no controle do vídeo.');
  });
  video.addEventListener('pause', () => {
    if (!switching && !video.error && video.readyState >= 2 && !video.ended) {
      wanted = false; message('Pausado.');
    }
  });
  video.addEventListener('play', () => { wanted = true; lastAdvance = performance.now(); });
  video.addEventListener('error', () => { if (!switching) retry(); });
  document.getElementById('resume').onclick = () => {
    wanted = true; failures = 0; connect();
  };
  const watchdog = setInterval(() => {
    if (!wanted || disposed || timer) return;
    if (!video.paused && Math.abs(video.currentTime - lastTime) > .1) {
      lastTime = video.currentTime; lastAdvance = performance.now();
    } else if (performance.now() - lastAdvance > 15000) retry();
  }, 1000);
  window.addEventListener('pagehide', () => {
    disposed = true; ++epoch; clearInterval(watchdog); clearTimeout(timer);
    probe?.abort(); detach();
  });
  Object.defineProperty(window, 'playerDiagnostics', {get: () => ({recoveries, wanted, switching})});
  connect();
})();
