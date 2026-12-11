"""Repackage complete local TS segments for CDN ingestion, without transcoding."""
import hashlib
import logging
import pathlib
import subprocess
import time
import uuid

class CDNPacker:
    def __init__(self, root, seconds=6):
        self.root=pathlib.Path(root)
        self.seconds=seconds
        self.waiting=[]
        self.direct_until = 0.0

    def push(self, item):
        ready=[]
        if item['break'] and self.waiting:
            ready.extend(self.flush_or_relay())
        if not self.waiting and time.monotonic() < self.direct_until and not (item['key'] or item['init']):
            ready.append(item)
            return ready
        self.waiting.append(item)
        if sum(i['duration'] for i in self.waiting)>=self.seconds:
            ready.extend(self.flush_or_relay())
        return ready

    def flush_or_relay(self):
        try:
            packed = self.flush()
        except subprocess.TimeoutExpired:
            # The input files are complete HLS segments already on disk.
            # A local remux timeout must not interrupt their publication.
            originals = self.waiting
            self.waiting = []
            if not self.direct_until:
                originals[0] = {**originals[0], 'break': True}
            self.direct_until = time.monotonic() + 60
            logging.warning('Empacotamento CDN excedeu o prazo. Publicando segmentos de origem por 60 s.')
            return originals
        if self.direct_until:
            packed['break'] = True
            self.direct_until = 0.0
        return [packed]

    def flush(self):
        items=self.waiting
        if any(i['key'] or i['init'] for i in items):
            raise ValueError('Empacotamento CDN exige MPEG-TS sem criptografia')
        name=hashlib.sha256(('|'.join(i['name'] for i in items)+':cdn-av-v1').encode()).hexdigest()+'.ts'
        temporary=self.root/(uuid.uuid4().hex+'.tmp.ts')
        try:
            media=b''.join((self.root/i['name']).read_bytes() for i in items)
            result=subprocess.run(['ffmpeg','-nostdin','-hide_banner','-v','error',
                '-copyts','-f','mpegts','-i','pipe:0','-map','0:v:0','-map','0:a:0?',
                '-c','copy','-mpegts_copyts','1','-mpegts_flags','+initial_discontinuity',
                '-muxdelay','0','-f','mpegts','-y',str(temporary)],
                input=media,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,timeout=15)
            if result.returncode or not temporary.exists() or temporary.stat().st_size==0:
                raise ValueError('Falha ao empacotar mídia para CDN')
            temporary.replace(self.root/name)
        finally:
            temporary.unlink(missing_ok=True)
        duration=sum(i['duration'] for i in items)
        self.waiting=[]
        return {'name':name,'duration':duration,'tags':(f'#EXTINF:{duration:.6f},',),
                'key':None,'init':None,'files':[name],'break':items[0]['break'],
                'download_seconds':sum(i['download_seconds'] for i in items)}
