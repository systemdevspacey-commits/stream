"""One ingest per enabled channel, parallel prefetch, atomic buffered HLS output."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import hashlib
import json
import math
import os
import pathlib
import queue
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from hls import parse_media, choose_variant


@dataclass
class Entry:
    segment: object
    generation: int
    first_seen: float = field(default_factory=time.monotonic)
    future: object = None
    result: object = None
    attempts: int = 0
    retry_at: float = 0


class Relay:
    mode = 'relay'
    speed = None
    player_recoveries = 0

    def __init__(self, channel, root, provider, *, autostart=True, fetcher=None):
        self.channel, self.provider = channel, provider
        self.root = pathlib.Path(root) / channel['key']
        self.root.mkdir(parents=True, exist_ok=True)
        self.status, self.last_error = 'preparando buffer', None
        self.retries = self.renewals = self.gaps = self.segment_count = 0
        self.last_segment_at = None
        self.buffer_seconds = 0.0
        self.download_seconds = 0.0
        self.diagnostics = deque(maxlen=12)
        self.stop_event, self.refresh_event = threading.Event(), threading.Event()
        self.updates = queue.Queue(maxsize=16)
        self.pending, self.history = {}, deque()
        self.generation = 0
        self.cache_session = uuid.uuid4().hex
        self.expected = None
        self.source_high = -1
        self.source_first = None
        self.source_url = None
        self.source_signature = None
        self.source_ids = list(dict.fromkeys([channel.get('id')] + channel.get('fallback_ids', [])))
        self.source_cursor = 0
        self.source_switched_at = time.monotonic()
        self.ingested_source_id = None
        self.break_next = False
        self.discontinuities_removed = 0
        self.version, self.target = 3, 6
        self.local_sequence = int(time.time() * 1000)
        self.resume_sequence()
        self.min_buffer = float(os.environ.get('BUFFER_SECONDS', '20'))
        self.window_seconds = max(60.0, self.min_buffer * 3)
        self.packer = None
        if channel.get('cdn_pack_seconds'):
            from cdn_pack import CDNPacker
            self.packer = CDNPacker(self.root, float(channel['cdn_pack_seconds']))
            self.min_buffer = max(30.0, self.min_buffer)
            self.window_seconds = max(90.0, self.min_buffer * 3)
        self.published = False
        self.last_publish = 0.0
        self.fetcher = fetcher or self.fetch
        self.fetch_workers = getattr(type(provider), 'fetch_workers', 6)
        self.asset_locks, self.asset_lock = {}, threading.Lock()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.poller = threading.Thread(target=self.poll, daemon=True)
        if autostart:
            self.poller.start()
            self.thread.start()

    def resume_sequence(self):
        manifest = self.root / 'index.m3u8'
        try:
            if time.time() - manifest.stat().st_mtime > 35:
                return
            lines = manifest.read_text().splitlines()
        except (FileNotFoundError, UnicodeError):
            return
        # A player may still be consuming this window while capture restarts.
        # Keep sequence numbers adjacent and mark the new source timeline.
        values = dict(line.split(':', 1) for line in lines if line.startswith(
            ('#EXT-X-MEDIA-SEQUENCE:', '#EXT-X-DISCONTINUITY-SEQUENCE:')))
        media = values.get('#EXT-X-MEDIA-SEQUENCE', '')
        discontinuities = values.get('#EXT-X-DISCONTINUITY-SEQUENCE', '0')
        count = sum(line.startswith('#EXTINF:') for line in lines)
        if count and re.fullmatch(r'[0-9]{1,20}', media) and re.fullmatch(r'[0-9]{1,20}', discontinuities):
            self.local_sequence = int(media) + count
            self.discontinuities_removed = int(discontinuities) + lines.count('#EXT-X-DISCONTINUITY')
            self.break_next = True

    def fetch(self, url):
        if getattr(type(self.provider), 'fetch', None):
            return self.provider.fetch(url)
        request = urllib.request.Request(url, headers={'User-Agent': 'RESTREEM/2.0', 'Accept': '*/*'})
        with self.provider.opener.open(request, timeout=18) as response:
            length = response.headers.get('Content-Length')
            data = response.read(64 * 1024 * 1024 + 1)
            if len(data) > 64 * 1024 * 1024 or not data:
                raise ValueError('Tamanho de mídia inválido')
            if length and len(data) != int(length):
                raise OSError('Download incompleto')
            return data

    def read_playlist(self, url):
        if getattr(type(self.provider), 'playlist', None):
            return self.provider.playlist(url)
        return self.fetcher(url).decode('utf-8-sig'), url

    def poll(self):
        url, failures = None, 0
        source_id = self.source_ids[0]
        previous_signature, progressed = None, time.monotonic()
        while not self.stop_event.is_set():
            began = time.monotonic()
            try:
                self.recover_stalled_source()
                if not url or self.refresh_event.is_set():
                    self.refresh_event.clear()
                    source_id = self.source_ids[self.source_cursor]
                    url = self.provider.resolve(source_id)
                    self.renewals += 1
                data, url = self.read_playlist(url)
                if '#EXT-X-STREAM-INF:' in data:
                    url = choose_variant(data, url)
                    data, url = self.read_playlist(url)
                playlist = parse_media(data, url)
                signature = (playlist.segments[-1].sequence, playlist.segments[-1].uri)
                if signature != previous_signature:
                    progressed = time.monotonic()
                    previous_signature = signature
                elif time.monotonic() - progressed > max(30, playlist.target * 5):
                    self.refresh_event.set()
                    self.rotate_source()
                    progressed = time.monotonic()
                self.updates.put((playlist, url, source_id), timeout=1)
                failures = 0
            except Exception as error:
                failures += 1
                self.retries += 1
                self.last_error = self.describe(error)
                self.diagnostics.append({'at': time.time(), 'stage': 'playlist', 'error': self.last_error})
                if getattr(error, 'code', None) == 401:
                    self.provider.authenticated = False
                if failures >= 2:
                    url = None
                    if self.rotate_source():
                        failures = 0
            # Polling never waits for segment downloads.
            interval = min(3.0, max(1.0, self.target / 2)) if not failures else min(10, failures * 2)
            self.stop_event.wait(max(.25, interval - (time.monotonic() - began)))

    def rotate_source(self):
        if len(self.source_ids) < 2:
            return False
        self.source_cursor = (self.source_cursor + 1) % len(self.source_ids)
        self.source_switched_at = time.monotonic()
        self.diagnostics.append({'at': time.time(), 'stage': 'source-fallback',
                                 'source_id': self.source_ids[self.source_cursor]})
        return True

    def recover_stalled_source(self):
        # A playlist can advance while every media download fails.
        deadline = max(45, self.target * 6)
        if time.monotonic() - self.source_switched_at <= deadline:
            return False
        if self.last_segment_at and time.time() - self.last_segment_at <= deadline:
            return False
        if not self.rotate_source():
            # One channel can still have multiple CDNs/session URLs. Renew it
            # when playlists advance but no media arrives, even without an
            # explicit fallback channel or an HTTP error that triggers renewal.
            self.source_switched_at = time.monotonic()
            self.diagnostics.append({'at': time.time(), 'stage': 'source-refresh',
                                     'reason': 'media-stalled'})
        self.refresh_event.set()
        return True

    @staticmethod
    def describe(error):
        code = getattr(error, 'code', None)
        if code:
            return f'Origem respondeu HTTP {code}'
        if isinstance(error, ValueError):
            return str(error)
        reason = getattr(error, 'reason', None)
        if isinstance(reason, OSError):
            number = getattr(reason, 'errno', None)
            return type(reason).__name__ + (f' (errno {number})' if number is not None else '')
        return type(error).__name__

    def ingest(self, playlist, url, source_id=None):
        first, last = playlist.segments[0].sequence, playlist.segments[-1].sequence
        initial = getattr(type(self.provider), 'initial_segments', len(playlist.segments))
        start = playlist.segments[max(0, len(playlist.segments) - initial)].sequence
        # A refreshed origin may restart numbering. Preserve our public sequence.
        signature = (last, playlist.segments[-1].uri)
        switched = source_id is not None and self.ingested_source_id is not None and source_id != self.ingested_source_id
        reset = self.expected is not None and (switched or (last < self.source_high and (
            url != self.source_url or signature != self.source_signature)))
        if reset:
            self.diagnostics.append({'at': time.time(), 'stage': 'origin-reset',
                                     'previous_sequence': self.source_high, 'sequence': last})
            self.generation += 1
            for entry in self.pending.values():
                if entry.future:
                    entry.future.cancel()
            self.pending.clear()
            self.expected = start
            self.break_next = True
            self.source_high = -1
        self.source_url = url
        self.ingested_source_id = source_id
        self.source_first = first
        self.source_signature = signature
        self.source_high = max(self.source_high, last)
        self.target, self.version = max(self.target, playlist.target), max(self.version, playlist.version)
        if self.expected is None:
            self.expected = start
        for segment in playlist.segments:
            if segment.sequence < self.expected:
                continue
            entry = self.pending.get(segment.sequence)
            if entry is None:
                self.pending[segment.sequence] = Entry(segment, self.generation)
            elif entry.future is None and entry.result is None:
                entry.segment = segment  # Renewed signed URLs for the same sequence.

    def asset(self, url, suffix, generation):
        # Origins may reuse segment, key and init URLs after restarting. Keep
        # old files available for viewers, but never reuse them for a new epoch.
        identity = f'{self.cache_session}:{generation}:{url}'
        name = hashlib.sha256(identity.encode()).hexdigest() + suffix
        with self.asset_lock:
            gate = self.asset_locks.setdefault(name, threading.Lock())
        with gate:
            file = self.root / name
            if not file.exists():
                data = self.fetcher(url)
                temporary = file.with_suffix(file.suffix + '.' + uuid.uuid4().hex + '.tmp')
                temporary.write_bytes(data)
                temporary.replace(file)
        return name

    def download(self, entry):
        if self.stop_event.is_set():
            raise RuntimeError('Captura encerrada')
        started = time.monotonic()
        segment = entry.segment
        files = []
        def tag_local(tag):
            if not tag:
                return None
            def replace(match):
                name = self.asset(match[1], '.bin', entry.generation)
                files.append(name)
                return 'URI="' + name + '"'
            return re.sub(r'URI="([^"]+)"', replace, tag)
        key, init = tag_local(segment.key), tag_local(segment.init)
        name = self.asset(segment.uri, '.ts' if segment.init is None else '.m4s', entry.generation)
        files.append(name)
        return {'name': name, 'duration': segment.duration, 'tags': segment.tags,
                'key': key, 'init': init, 'files': files,
                'download_seconds': time.monotonic() - started}

    def collect(self, pool):
        for sequence, entry in list(self.pending.items()):
            if entry.future and entry.future.done():
                try:
                    entry.result = entry.future.result()
                except Exception as error:
                    self.retries += 1
                    self.last_error = self.describe(error)
                    self.diagnostics.append({'at': time.time(), 'stage': 'segment',
                                             'sequence': sequence, 'error': self.last_error})
                    entry.retry_at = time.monotonic() + min(5, entry.attempts)
                    if getattr(error, 'code', None) in (401, 403, 404, 410):
                        self.refresh_event.set()
                entry.future = None
        # Limit queued work so an unavailable origin cannot grow memory without bound.
        inflight = sum(entry.future is not None for entry in self.pending.values())
        for sequence in sorted(self.pending, key=lambda s: (self.pending[s].attempts > 1, s)):
            entry = self.pending[sequence]
            if inflight >= self.fetch_workers:
                break
            if entry.result is None and entry.future is None and time.monotonic() >= entry.retry_at:
                entry.attempts += 1
                entry.future = pool.submit(self.download, entry)
                inflight += 1

    def advance(self):
        changed = False
        while self.expected is not None:
            entry = self.pending.get(self.expected)
            if entry is None or entry.result is None:
                # Only recover across a genuine missing sequence after a bounded wait.
                later = [s for s, e in self.pending.items() if s > self.expected and e.result is not None]
                deadline_entry = entry or (self.pending[min(later)] if later else None)
                expired = (self.source_first is not None and self.expected < self.source_first
                           and (entry is None or entry.future is None))
                wait = max(6, self.target * 2) if expired else max(30, self.target * 6)
                if later and deadline_entry and time.monotonic() - deadline_entry.first_seen > wait:
                    if entry and entry.future:
                        entry.future.cancel()
                    self.expected = min(later)
                    self.break_next = True
                    self.gaps += 1
                    self.last_error = 'Trecho indisponível na origem; retomada com descontinuidade'
                    self.diagnostics.append({'at': time.time(), 'stage': 'gap-recovery',
                                             'sequence': self.expected, 'expired': expired})
                    continue
                break
            item = {**entry.result,
                    'break': self.break_next or '#EXT-X-DISCONTINUITY' in entry.result['tags']}
            self.break_next = False
            ready = self.packer.push(item) if self.packer else [item]
            for packed in ready:
                packed['sequence'] = self.local_sequence
                self.local_sequence += 1
                self.history.append(packed)
                self.segment_count += 1
                self.last_segment_at = time.time()
                self.last_error = None
                self.download_seconds = packed['download_seconds']
                changed = True
            del self.pending[self.expected]
            self.expected += 1
        # Entries skipped during recovery are no longer publishable.
        for sequence in list(self.pending):
            if self.expected is not None and sequence < self.expected:
                self.pending.pop(sequence)
        duration = sum(item['duration'] for item in self.history)
        while len(self.history) > 3 and duration - self.history[0]['duration'] >= self.window_seconds:
            removed = self.history.popleft()
            duration -= removed['duration']
            self.discontinuities_removed += int(removed['break'])
        self.buffer_seconds = round(duration, 2)
        if changed and (self.published or duration >= self.min_buffer):
            self.publish()
        if not self.published:
            self.status = 'preparando buffer'
        elif self.last_segment_at and time.time() - self.last_segment_at > max(15, self.target * 3):
            self.status = 'origem instável'
        else:
            self.status = 'ao vivo'

    def publish(self):
        items = list(self.history)
        lines = ['#EXTM3U', f'#EXT-X-VERSION:{max(3, self.version)}',
                 f'#EXT-X-TARGETDURATION:{max(self.target, math.ceil(max(i["duration"] for i in items)))}',
                 f'#EXT-X-MEDIA-SEQUENCE:{items[0]["sequence"]}',
                 f'#EXT-X-DISCONTINUITY-SEQUENCE:{self.discontinuities_removed}',
                 f'#EXT-X-START:TIME-OFFSET=-{self.min_buffer:.3f},PRECISE=NO']
        previous_key = previous_init = None
        for item in items:
            if item['break']:
                lines.append('#EXT-X-DISCONTINUITY')
            if item['key'] != previous_key:
                lines.append(item['key'] or '#EXT-X-KEY:METHOD=NONE')
                previous_key = item['key']
            if item['init'] and item['init'] != previous_init:
                lines.append(item['init'])
                previous_init = item['init']
            lines.extend(tag for tag in item['tags'] if tag != '#EXT-X-DISCONTINUITY')
            lines.append(item['name'])
        temporary = self.root / 'index.m3u8.tmp'
        temporary.write_text('\n'.join(lines) + '\n')
        temporary.replace(self.root / 'index.m3u8')
        self.published, self.last_publish = True, time.monotonic()

    def cleanup(self):
        referenced = {name for item in self.history for name in item['files']}
        if self.packer:
            referenced.update(name for item in self.packer.waiting for name in item['files'])
        for entry in self.pending.values():
            if entry.result:
                referenced.update(entry.result['files'])
        for pattern in ('*.ts', '*.m4s', '*.bin'):
            for file in self.root.glob(pattern):
                if file.name not in referenced and time.time() - file.stat().st_mtime > 180:
                    file.unlink(missing_ok=True)
                    with self.asset_lock:
                        self.asset_locks.pop(file.name, None)

    def run(self):
        cleanup_at = time.monotonic()
        try:
            with ThreadPoolExecutor(max_workers=self.fetch_workers, thread_name_prefix='hls-fetch') as pool:
                try:
                    while not self.stop_event.is_set():
                        while True:
                            try:
                                update = self.updates.get_nowait()
                            except queue.Empty:
                                break
                            self.ingest(*update)
                        self.collect(pool)
                        self.advance()
                        if time.monotonic() - cleanup_at > 30:
                            self.cleanup()
                            cleanup_at = time.monotonic()
                        self.stop_event.wait(.2)
                finally:
                    pool.shutdown(wait=False, cancel_futures=True)
        except Exception as error:
            self.last_error = self.describe(error)
            self.status = 'erro no relay'
            self.stop_event.set()
        finally:
            if self.status != 'erro no relay':
                self.status = 'parado'

    def stop(self):
        self.stop_event.set()
        if self.poller.is_alive():
            self.poller.join(timeout=26)
        if self.thread.is_alive():
            self.thread.join(timeout=40)
