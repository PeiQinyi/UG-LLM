"""Verify the beginning of a video during a single high quality transfer.

Only the already validated download transport opens network connections. The
decoders accept bytes on stdin and never receive platform URLs.
"""
from contextlib import closing
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import math
import sqlite3
import subprocess
import threading
import time
import zlib

import numpy as np
from .video_match import (FPS, AUDIO_FPS, BANDS, MAX_SECONDS, WIDTH, HEIGHT, Print, ffmpeg,
                          audio_features, image_scores, overlap, screen, soundtrack, Unchecked)


class PrefixHit(Exception):
    """The decision has been committed; close all open transfers immediately."""


def seconds_for(duration):
    try:
        value = float(duration)
    except (TypeError,ValueError):
        return 0
    if not 0 < value <= MAX_SECONDS:
        return 0
    return math.ceil(value * .30 * FPS) / FPS


def prefix(fp,seconds):
    n=round(seconds*FPS)
    m=round(seconds*AUDIO_FPS)-3
    if seconds<4 or len(fp.picture)<n or len(fp.sound)<m:
        return None
    return Print("",fp.picture[:n],fp.sound[:m])


def same_start(sample,other):
    """Do not align an opening to an arbitrary later passage of the reference."""
    ref=prefix(other,sample.seconds)
    if ref is None:
        return None
    lag,score=soundtrack(sample.sound,ref.sound,1)
    if abs(lag)>2 or score<.67:
        return None
    left,right=screen(sample.picture),screen(ref.picture)
    shift=round(lag*FPS/AUDIO_FPS)
    same,motion=image_scores(left,right,shift,mask=True)
    # A fractional frame of container timestamp drift can reduce motion
    # correlation, even when every visual sample and the audio match.
    if same.mean()<.96 or motion<.72:
        return None
    # Test each consecutive portion, so a shared intro cannot mask a
    # different demonstration or narration later within the first 30%.
    a,b=overlap(sample.sound,ref.sound,lag)
    a,b=a.astype(np.float32)/120,b.astype(np.float32)/120
    active=np.any(a!=0,axis=1)|np.any(b!=0,axis=1)
    correlation=(a*b).sum(axis=1)
    chunks=max(1,math.ceil(sample.seconds/5))
    for images,energy,used in zip(np.array_split(same,chunks),
                                  np.array_split(correlation,chunks),
                                  np.array_split(active,chunks)):
        if images.mean()<.89 or (used.sum()>=4 and energy.sum()/used.sum()<.47):
            return None
    return (f"前 30% 音画一致，核验至 {sample.seconds:.2f} 秒，"
            f"画面匹配 {same.mean():.0%}，音轨相关度 {min(1,score):.2f}，后续内容未参与此次判断。")


def find(c, sample, url):
    if sample is None:
        return None
    # Compare only earlier, active material. Never use an incomplete
    # fingerprint as a library reference.
    for other,pic,sound in c.execute("""
        SELECT f.url,f.picture,f.sound FROM fingerprints f
        JOIN checks k USING(url) JOIN links l USING(url)
        WHERE f.seconds>=? AND k.state IN ('clear','kept','partial')
          AND l.rowid < (SELECT rowid FROM links WHERE url=?)""",
        (sample.seconds,url)):
        # Only inflate the required prefix of each compressed sequence.
        n = round(sample.seconds * AUDIO_FPS) - 3
        raw = zlib.decompressobj().decompress(sound,n*(len(BANDS)-1))
        if len(raw)<n*(len(BANDS)-1):
            continue
        audio = np.frombuffer(raw,np.int8).reshape(n,-1)
        images = zlib.decompressobj().decompress(pic,sample.picture.nbytes)
        picture = np.frombuffer(images,np.uint8).reshape(-1,HEIGHT,WIDTH)
        evidence=same_start(sample,Print("",picture,audio))
        if evidence:
            return other,evidence
    return None


class Gate:
    def __init__(self,db,url,duration):
        self.db,self.url,self.duration=db,url,duration
        self.checked=False

    def compare(self,sample):
        with closing(sqlite3.connect(self.db,timeout=15)) as c,c:
            hit=find(c,sample,self.url)
            if not hit:
                self.checked=True
                c.execute("""UPDATE checks SET detail='前 30% 未判重，正在继续下载并核对全片。'
                             WHERE url=? AND state='pending'""",(self.url,))
                return False
            other,reason=hit
            c.execute("BEGIN IMMEDIATE")
            if not c.execute("""SELECT 1 FROM checks WHERE url=? AND state IN ('clear','kept','partial')""",
                             (other,)).fetchone():
                return False
            updated=c.execute("""UPDATE checks SET state='duplicate',related=?,detail=?
                WHERE url=? AND state='pending' AND local_path IS NULL AND EXISTS
                (SELECT 1 FROM resources WHERE url=? AND quick=0)""",
                (other,reason,self.url,self.url)).rowcount
            if updated:
                c.execute("UPDATE resources SET quick=3,duration=? WHERE url=?",(self.duration,self.url))
            return bool(updated)


class Decoder:
    """One bounded pipe per track, or a single pipe for a muxed stream."""
    def __init__(self,group,index):
        self.group,self.index=group,index
        self.proc=None
        self.finished=False
        self.timer=None

    def start(self):
        g=self.group
        common=["-t",str(g.seconds),"-threads","1"]
        args=[ffmpeg(),"-hide_banner","-nostdin","-loglevel","error","-threads","2",
              "-protocol_whitelist","pipe","-format_whitelist",
              "mov,matroska,webm,flv,avi,mpegts,mpeg,aac,mp3,wav","-i","pipe:0"]
        if self.index==0:
            args.extend(["-map","0:v:0",*common,"-vf",
                         f"fps={FPS},scale={WIDTH}:{HEIGHT}:flags=area,format=gray",
                         "-f","rawvideo",str(g.picture)])
        if self.index==1 or not g.split:
            args.extend(["-map","0:a:0",*common,"-ac","1","-ar","8000","-f","s16le",str(g.audio)])
        self.proc=subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
        self.timer=threading.Timer(600,self.proc.kill)
        self.timer.daemon=True
        self.timer.start()

    def stop(self):
        if self.timer:
            self.timer.cancel()
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        if self.proc and self.proc.stdin:
            try:
                self.proc.stdin.close()
            except OSError:
                pass

    def __call__(self,block,duration=None):
        g=self.group
        if self.finished:
            return
        if g.skip.is_set():
            self.stop()
            self.finished=True
            return
        if not self.proc:
            if not g.seconds and self.index==1:
                g.duration_ready.wait(timeout=25)
            if not g.seconds and duration and self.index==0:
                g.set_duration(duration)
            if g.seconds<4:
                g.cancel()
                return
            self.start()
        try:
            self.proc.stdin.write(block)
        except OSError:
            self.finish()
            return
        if self.proc.poll() is not None:
            self.finish()

    def finish(self):
        if self.finished or not self.proc or self.group.skip.is_set():
            return
        self.finished=True
        try:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            if self.proc.wait(timeout=30)!=0:
                self.group.cancel()
                return
        except subprocess.TimeoutExpired:
            self.group.cancel()
            return
        finally:
            self.stop()
        self.group.arrive()


class Transfer:
    """Synchronize independently-served audio and video at one time boundary."""
    def __init__(self,folder,gate,split):
        self.gate,self.split=gate,split
        self.picture=Path(folder)/"prefix.gray"
        self.audio=Path(folder)/"prefix.pcm"
        self.seconds=seconds_for(gate.duration)
        self.skip=threading.Event()
        self.duration_ready=threading.Event()
        self.hit=False
        self.barrier=threading.Barrier(2 if split else 1,action=self.decide)
        self.lock=threading.Lock()
        self.total=0

    def set_duration(self,duration):
        with self.lock:
            if not self.seconds:
                self.gate.duration=duration
                self.seconds=seconds_for(duration)
                self.duration_ready.set()

    def cancel(self):
        self.skip.set()
        self.duration_ready.set()
        self.barrier.abort()

    def decide(self):
        frames=round(self.seconds*FPS)
        samples=round(self.seconds*8000)
        if (not self.picture.exists() or not self.audio.exists()
                or self.picture.stat().st_size<frames*HEIGHT*WIDTH
                or self.audio.stat().st_size<samples*2):
            return
        picture=np.fromfile(self.picture,np.uint8,count=frames*HEIGHT*WIDTH).reshape(-1,HEIGHT,WIDTH)
        sound=audio_features(np.fromfile(self.audio,"<i2",count=samples))
        self.hit=self.gate.compare(Print("",picture,sound))

    def arrive(self):
        try:
            self.barrier.wait(timeout=120)
        except threading.BrokenBarrierError:
            pass
        if self.hit:
            raise PrefixHit()

    def download(self,folder,sources,budget,deadline,stopped):
        from .source_media import read_stream
        failed=threading.Event()
        def interrupted():
            return failed.is_set() or stopped()
        def track(index):
            dest=Path(folder)/f"media-{index}.bin"
            source=sources[index]
            options=[source,*source.get("alternates",[])]
            decoder=Decoder(self,index)
            received=0
            def observe(block,duration=None):
                nonlocal received
                with self.lock:
                    received+=len(block)
                    self.total+=len(block)
                    if self.total>budget:
                        raise Unchecked("文件超过 2 GB，请上传视频补查。")
                try:
                    decoder(block,duration)
                except (OSError,subprocess.SubprocessError):
                    self.cancel()
            try:
                for pos,candidate in enumerate(options):
                    try:
                        read_stream(candidate,dest,budget,deadline,interrupted,observe=observe)
                        decoder.finish()
                        return dest
                    except (OSError,Unchecked):
                        self.cancel()
                        decoder.stop()
                        if interrupted() or time.monotonic()>=deadline or pos==len(options)-1:
                            raise
                        with self.lock:
                            self.total-=received
                            received=0
            except PrefixHit:
                raise
            except Exception:
                failed.set()
                self.cancel()
                raise
            finally:
                decoder.stop()
                if not decoder.finished:
                    self.cancel()
        if not self.split:
            return [track(0)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(track,range(2)))
