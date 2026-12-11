"""Teste opt-in: captura real, queda forçada e leitura do HLS recuperado.

Executar com credenciais no ambiente e FFmpeg instalado. Não imprime URLs.
"""
import pathlib
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from provider import WorkTV
from streams import Stream


def await_signal(worker, deadline=75, previous=None):
    expires = time.monotonic() + deadline
    while time.monotonic() < expires:
        file = worker.root / 'index.m3u8'
        if file.exists() and worker.status == 'ao vivo':
            text = file.read_text()
            segments = [x for x in text.splitlines() if x and not x.startswith('#')]
            if segments and (previous is None or segments[-1].split('-')[0] != previous.split('-')[0]):
                segment = worker.root / segments[-1]
                if segment.exists() and segment.stat().st_size > 0:
                    return segments[-1]
        time.sleep(1)
    raise RuntimeError('Sinal não ficou disponível dentro do prazo; estado: '+worker.status)


if __name__ == '__main__':
    provider = WorkTV()
    channel = next(c for c in provider.channels() if c['title'] == 'Canal Rural FHD')
    channel['key'] = 'integration'
    with tempfile.TemporaryDirectory() as directory:
        worker = Stream(channel, directory, provider)
        try:
            first = await_signal(worker)
            print('Captura real: playlist e segmento gerados.', flush=True)
            retries_before = worker.retries
            worker.process.terminate()
            worker.process.wait(timeout=10)
            recovered = await_signal(worker, previous=first)
            assert worker.retries > retries_before
            print('Recuperação após queda: novo segmento gerado. Reconexões:', worker.retries, flush=True)
        finally:
            worker.stop()
