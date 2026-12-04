"""Archive receive and actually transmitted audio by conversation frequency."""
from array import array
from collections import deque
from ctypes import CDLL, POINTER, c_int, c_short, c_ubyte, c_void_p
from ctypes.util import find_library
from datetime import datetime
import json
from pathlib import Path
from queue import Empty, Full, Queue
import re
from threading import Event, Lock, Thread
from time import monotonic

from .denoise import ALAW
from .lcd import frequency_candidate, text_cells


RECORDING_NAME = re.compile(
    r'(?:[A-Z0-9]{1,6}-[0-9]{1,3}_)?(?P<hour>\d{4}-\d{2}-\d{2}_\d{2})_\d{3}\.\d{3,5}\.mp3'
)
FREQUENCY_GUARD = .35
RECORDING_GAIN = 10
MP3_BITRATE_KBPS = 24
RECORDING_PCM = tuple(max(-32768, min(32767, sample * RECORDING_GAIN)) for sample in ALAW)


def receive_frequencies(cells):
    # The audio packet itself has no band or frequency identifier.
    if any(cells[i] is None or cells[i] & 0x40 for i in (0x0e, 0x1c)):
        return ()
    frequencies = set()
    for offset, flags in ((3, 0x0f), (17, 0x1d)):
        if cells[flags] is not None and cells[flags] & 0x40:
            raw = text_cells(cells, offset)
            frequency = frequency_candidate(raw)
            if not frequency or raw[6] not in 'O0257 ':
                continue
            frequencies.add(frequency + {'2': '25', '5': '50', '7': '75'}.get(raw[6], ''))
    return tuple(sorted(frequencies))


def transmit_frequencies(snapshot):
    """Latch the displayed MAIN channel before TX can replace the other LCD with MUTE."""
    flags = snapshot.get('flags', [])
    lcd = snapshot.get('lcd', [])
    main = [side for side, labels in enumerate(flags) if 'MAIN' in labels]
    if len(main) != 1 or main[0] >= len(lcd):
        return ()
    raw = lcd[main[0]]
    if not isinstance(raw, str):
        return ()
    frequency = frequency_candidate(raw)
    if len(raw) < 7 or not frequency or raw[6] not in 'O0257 ':
        return ()
    return (frequency + {'2': '25', '5': '50', '7': '75'}.get(raw[6], ''),)


class Mp3Encoder:
    def __init__(self):
        self.lib = CDLL(find_library('mp3lame') or 'libmp3lame.so.0')
        self.lib.lame_init.restype = c_void_p
        self.lib.lame_close.argtypes = [c_void_p]
        self.lib.lame_init_params.argtypes = [c_void_p]
        self.lib.lame_encode_buffer.argtypes = [c_void_p, POINTER(c_short), POINTER(c_short),
                                                c_int, POINTER(c_ubyte), c_int]
        self.lib.lame_encode_flush.argtypes = [c_void_p, POINTER(c_ubyte), c_int]
        for name in ('in_samplerate', 'out_samplerate', 'num_channels', 'brate', 'bWriteVbrTag'):
            getattr(self.lib, 'lame_set_' + name).argtypes = [c_void_p, c_int]
        self.state = self.lib.lame_init()
        if not self.state:
            raise OSError('MP3 编码器初始化失败')
        for name, value in (('in_samplerate', 8000), ('out_samplerate', 8000),
                            ('num_channels', 1), ('brate', MP3_BITRATE_KBPS), ('bWriteVbrTag', 0)):
            getattr(self.lib, 'lame_set_' + name)(self.state, value)
        if self.lib.lame_init_params(self.state) < 0:
            self.lib.lame_close(self.state)
            raise OSError('MP3 编码器参数无效')
        self.output = (c_ubyte * 8192)()

    def encode(self, frame, *, transmit=False):
        # RX keeps its existing boost; microphone audio is already at send level.
        table = ALAW if transmit else RECORDING_PCM
        pcm = array('h', (table[b] for b in frame))
        samples = (c_short * len(pcm)).from_buffer(pcm)
        size = self.lib.lame_encode_buffer(self.state, samples, samples, len(samples),
                                           self.output, len(self.output))
        if size < 0:
            raise OSError('MP3 编码失败')
        return bytes(self.output[:size])

    def finish(self):
        try:
            size = self.lib.lame_encode_flush(self.state, self.output, len(self.output))
            if size < 0:
                raise OSError('MP3 编码收尾失败')
            return bytes(self.output[:size])
        finally:
            self.lib.lame_close(self.state)


class Recorder:
    def __init__(self, directory, *, station=None):
        self.directory = Path(directory)
        self.filename_prefix = f'{station.callsign}-{station.ssid}_' if station else ''
        self.queue = Queue(maxsize=512)
        self.halt = Event()
        self.lock = Lock()
        self.file_lock = Lock()
        self.writing = set()
        self.thread = None
        self.enabled = False
        self.frequencies = ()
        self.tx_frequencies = ()
        self.tx_seen = 0
        self.dropped = 0
        self.busy_drops = 0
        self.error = None
        self._route = ()

    def set_enabled(self, enabled):
        with self.lock:
            if not enabled:
                self.enabled = False
                self.halt.set()
                if self.thread:
                    self.thread.join(timeout=3)
                self.frequencies = ()
                self.tx_frequencies = ()
                return
            if self.enabled:
                return
            if self.thread and self.thread.is_alive():
                raise OSError('正在关闭上一轮录音')
            self.directory.mkdir(parents=True, exist_ok=True)
            Mp3Encoder().finish()
            self.queue = Queue(maxsize=512)
            self.halt.clear()
            self.error = None
            self._route = ()
            self.dropped = 0
            self.busy_drops = 0
            self.tx_frequencies = ()
            self.tx_seen = 0
            self.thread = Thread(target=self.run, daemon=True)
            self.enabled = True
            self.thread.start()

    def submit_tx(self, frequencies, frame):
        self.submit(frequencies, frame, source='tx')

    def submit(self, frequencies, frame=None, *, source='rx'):
        # File shutdown/encoder startup must never stall the radio's PTT worker.
        if not self.enabled:
            return
        if not self.lock.acquire(blocking=False):
            if frame is not None:
                self.busy_drops += 1
            return
        try:
            if not self.enabled:
                return
            if source == 'rx':
                if frequencies == self._route and frame is None:
                    return
                self._route = frequencies
            try:
                self.queue.put_nowait((monotonic(), datetime.now().astimezone(), frequencies, frame, source))
            except Full:
                self.error = '录音队列积压，已停止录音'
                self.enabled = False
                self.halt.set()
        finally:
            self.lock.release()

    def delete(self, name):
        with self.file_lock:
            path = self.directory / name
            if name in self.writing:
                raise BlockingIOError('录音文件正在写入，请稍后再删除')
            if path.is_symlink() or not path.is_file():
                raise FileNotFoundError(name)
            path.unlink()

    def status(self):
        files = []
        for path in self.directory.glob('*.mp3'):
            match = RECORDING_NAME.fullmatch(path.name)
            if match and path.is_file() and not path.is_symlink():
                try:
                    size = path.stat().st_size
                except FileNotFoundError:
                    continue
                if size:
                    files.append((match['hour'], path.name, size))
        return {'enabled': self.enabled, 'frequencies': tuple(sorted(set(self.frequencies) | (set(self.tx_frequencies) if monotonic() - self.tx_seen < 1 else set()))),
                'skipped_frames': self.dropped + self.busy_drops, 'error': self.error,
                'files': [{'name': name, 'size': size, 'duration': size / (MP3_BITRATE_KBPS * 125)}
                          for _, name, size in sorted(files, reverse=True)]}

    def run(self):
        since = {}
        last_audio = 0
        pending = deque()
        writers = {}
        hour = None
        skipped = {}

        def note_skip(date, reason, routes=()):
            self.dropped += 1
            key = (date.isoformat(timespec='seconds'), reason, tuple(routes))
            skipped[key] = skipped.get(key, 0) + 1

        def flush_skipped():
            if not skipped:
                return
            with (self.directory / 'unassigned.jsonl').open('a', encoding='utf-8') as log:
                for (stamp, reason, routes), count in skipped.items():
                    log.write(json.dumps({'time': stamp, 'reason': reason, 'frequencies': routes,
                                          'frames': count}, ensure_ascii=False) + '\n')
            skipped.clear()

        def close_file(frequency):
            encoder, output = writers.pop(frequency)
            try:
                with output:
                    output.write(encoder.finish())
            finally:
                with self.file_lock:
                    self.writing.discard(Path(output.name).name)

        def close_all():
            for frequency in list(writers):
                close_file(frequency)

        def write_audio(date, routes, frame, now, *, transmit=False):
            nonlocal hour, last_audio
            next_hour = date.strftime('%Y-%m-%d_%H')
            if hour != next_hour:
                close_all()
                hour = next_hour
            for frequency in routes:
                if frequency not in writers:
                    target = self.directory / f'{self.filename_prefix}{hour}_{frequency}.mp3'
                    with self.file_lock:
                        output = target.open('ab')
                        try:
                            writers[frequency] = Mp3Encoder(), output
                        except OSError:
                            output.close()
                            raise
                        self.writing.add(target.name)
                encoder, output = writers[frequency]
                output.write(encoder.encode(frame, transmit=transmit))
                last_audio = now

        def drain(now):
            while pending and now - pending[0][0] >= FREQUENCY_GUARD:
                stamp, date, routes, frame = pending.popleft()
                valid = [frequency for frequency in routes if since.get(frequency, float('inf')) <= stamp]
                if not valid:
                    note_skip(date, 'frequency_changed', routes)
                    continue
                write_audio(date, valid, frame, now)

        next_log = monotonic() + 2
        try:
            while not self.halt.is_set() or not self.queue.empty():
                try:
                    stamp, date, routes, frame, source = self.queue.get(timeout=.1)
                except Empty:
                    drain(monotonic())
                    flush_skipped()
                    if writers and monotonic() - last_audio >= 1:
                        close_all()
                    continue
                drain(stamp)
                if source == 'tx':
                    # The route was captured at PTT press, so there is no RX busy
                    # stabilisation delay and the first transmitted syllable is retained.
                    if routes:
                        self.tx_frequencies = routes
                        self.tx_seen = monotonic()
                        write_audio(date, routes, frame, stamp, transmit=True)
                    else:
                        note_skip(date, 'no_tx_main_frequency', routes)
                    if stamp >= next_log:
                        flush_skipped()
                        next_log = stamp + 2
                    continue
                if routes != self.frequencies:
                    for frequency in since.keys() - set(routes):
                        del since[frequency]
                        if frequency in writers:
                            close_file(frequency)
                    for frequency in routes:
                        since.setdefault(frequency, stamp)
                    self.frequencies = routes
                if frame is not None:
                    stable = tuple(frequency for frequency in routes if stamp - since[frequency] >= FREQUENCY_GUARD)
                    if stable:
                        pending.append((stamp, date, stable, frame))
                    else:
                        note_skip(date, 'stabilizing' if routes else 'no_busy_frequency', routes)
                if stamp >= next_log:
                    flush_skipped()
                    next_log = stamp + 2
            for _, date, routes, _ in pending:
                note_skip(date, 'recording_stopped', routes)
            flush_skipped()
        except (OSError, ValueError) as error:
            self.error = str(error)
        finally:
            self.enabled = False
            self.frequencies = ()
            self.tx_frequencies = ()
            try:
                close_all()
            except OSError as error:
                self.error = str(error)
