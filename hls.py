"""Strict HLS media parsing. Original media timestamps are never modified."""
from dataclasses import dataclass
import math
import re
from urllib.parse import urljoin, urlparse


def remote_url(base, value):
    result = urljoin(base, value)
    if urlparse(result).scheme not in ('http', 'https'):
        raise ValueError('Protocolo de mídia não suportado')
    return result


@dataclass(frozen=True)
class Segment:
    sequence: int
    uri: str
    duration: float
    tags: tuple
    key: str | None = None
    init: str | None = None


@dataclass(frozen=True)
class Playlist:
    segments: tuple
    target: int
    version: int
    ended: bool


def absolute_tag(line, base):
    return re.sub(r'URI="([^"]+)"', lambda m: 'URI="' + remote_url(base, m[1]) + '"', line)


def parse_media(text, base):
    if not text.lstrip().startswith('#EXTM3U'):
        raise ValueError('A origem não retornou HLS')
    sequence, target, version = 0, 6, 3
    key = init = duration = None
    tags, segments = [], []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith('#EXT-X-STREAM-INF:'):
            raise ValueError('Playlist principal precisa ser resolvida primeiro')
        if line.startswith('#EXT-X-MEDIA-SEQUENCE:'):
            sequence = int(line.split(':', 1)[1])
        elif line.startswith('#EXT-X-TARGETDURATION:'):
            target = int(line.split(':', 1)[1])
        elif line.startswith('#EXT-X-VERSION:'):
            version = int(line.split(':', 1)[1])
        elif line.startswith('#EXT-X-KEY:'):
            if 'METHOD=NONE' in line:
                key = None
            elif 'METHOD=AES-128' in line:
                key = absolute_tag(line, base)
            else:
                raise ValueError('Formato de proteção da origem não suportado')
        elif line.startswith('#EXT-X-MAP:'):
            if 'BYTERANGE=' in line:
                raise ValueError('Mapa com byte range não suportado')
            init = absolute_tag(line, base)
        elif line.startswith('#EXT-X-BYTERANGE:'):
            raise ValueError('Origem por byte range não suportada')
        elif line.startswith('#EXTINF:'):
            duration = float(line.split(':', 1)[1].split(',', 1)[0])
            if not math.isfinite(duration) or not 0 < duration <= 60:
                raise ValueError('Duração de segmento inválida')
            tags.append(line)
        elif line == '#EXT-X-DISCONTINUITY' or line.startswith('#EXT-X-PROGRAM-DATE-TIME:'):
            tags.append(line)
        elif line == '#EXT-X-GAP':
            raise ValueError('A origem anunciou um trecho ausente')
        elif not line.startswith('#'):
            if duration is None:
                raise ValueError('Segmento sem duração')
            segment_key = key
            # Local sequence differs from source sequence; preserve the source IV.
            if segment_key and 'IV=' not in segment_key:
                segment_key += ',IV=0x' + format(sequence, '032x')
            segments.append(Segment(sequence, remote_url(base, line), duration, tuple(tags), segment_key, init))
            sequence += 1
            duration, tags = None, []
    if not segments or len(segments) > 200:
        raise ValueError('Playlist vazia ou muito grande')
    return Playlist(tuple(segments), max(target, math.ceil(max(s.duration for s in segments))), version,
                    '#EXT-X-ENDLIST' in text)


def choose_variant(text, base):
    if '#EXT-X-MEDIA:' in text and 'TYPE=AUDIO' in text:
        raise ValueError('Origem com faixas de áudio separadas não suportada')
    variants, bandwidth = [], None
    for line in text.splitlines():
        if line.startswith('#EXT-X-STREAM-INF:'):
            match = re.search(r'(?:^|,)BANDWIDTH=(\d+)', line.split(':', 1)[1])
            bandwidth = int(match[1]) if match else 0
        elif line and not line.startswith('#') and bandwidth is not None:
            variants.append((bandwidth, remote_url(base, line)))
            bandwidth = None
    if not variants:
        raise ValueError('Playlist principal sem variante')
    return max(variants)[1]
