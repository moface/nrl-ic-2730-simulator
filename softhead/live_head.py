"""Single-owner NRL soft-head session. All UDP writes run on the worker."""
from collections import deque
from hashlib import sha256
from queue import Empty, Full, Queue
from threading import Event, Lock, Thread
from time import monotonic, sleep

from .nrl_endpoint import NrlEndpoint
from .recording import receive_frequencies, transmit_frequencies
from .lcd import apply_patch, decode_patch, text_cells, frequency_candidate

LEASE = 1.2
HOST_FRESH_TIMEOUT = 3
DISPLAY_POLL_INTERVAL = 2
TX_LIMIT = 60
RELEASE_DELAYS = (0, .07, .18, .45, .85, 1.4)
RELEASE = ((6, bytes.fromhex('fe16040000fd'), 4), (5, b'', 0))
PRESS = ((6, bytes.fromhex('fe16140000fd'), 0), (5, b'', 4))
KEYS = {
    'left-main': (0x0f, 0x40), 'right-main': (0x0f, 0x08),
    'left-vfo': (0x0e, 0x02), 'right-vfo': (0x0f, 0x02),
    'left-mr': (0x0e, 0x01), 'right-mr': (0x0f, 0x04),
    'moni': (0x0e, 0x04), 'low': (0x0e, 0x08),
    'mw': (0x0f, 0x20), 'menu': (0x0f, 0x10),
}

STARTUP_PANEL = bytes.fromhex('fe000001313030303030323030303030000000002121747444000000fd')
DIAL_STEPS = {'left-up': (0, 1), 'left-down': (0, -1),
              'right-up': (1, 1), 'right-down': (1, -1)}
VOLUME_FIELDS = {'volume-left': (0x12, 74), 'volume-right': (0x13, 74)}
SQL_FIELDS = {'sql-left': (0x14, 255), 'sql-right': (0x15, 255)}
PANEL_LEVELS = {**VOLUME_FIELDS, **SQL_FIELDS}
STARTUP_LEVELS = {name: STARTUP_PANEL[offset + 2] for name, (offset, _) in PANEL_LEVELS.items()}


def validate_startup_levels(levels):
    if not isinstance(levels, dict) or levels.keys() != PANEL_LEVELS.keys():
        raise ValueError('开机需要提供左右音量和静噪的位置')
    for name, (_, maximum) in PANEL_LEVELS.items():
        value = levels[name]
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError('旋钮设定超出范围')


def encode_control_bytes(offset, values):
    encoded = bytearray((0xfe, offset))
    for value in values:
        encoded.extend((0xff, value & 0x0f) if value >= 0xfd else (value,))
    encoded.append(0xfd)
    return bytes(encoded)


HM207_KEYS = {
    'main': 0x32, 'vfo': 0x38, 'up': 0x12, 'down': 0x02,
    'volup': 0x71, 'voldown': 0x61, 'sqlup': 0x51, 'sqldown': 0x41,
    'f1': 0x18, 'f2': 0x14, 'ent': 0x08, 'clr': 0x04,
    'decimal': 0x48, 'ce': 0x42,
    '1': 0x78, '2': 0x74, '3': 0x72, '4': 0x68, '5': 0x64,
    '6': 0x62, '7': 0x58, '8': 0x54, '9': 0x52, '0': 0x44,
}
METER_LEVELS = {0: 0, 1: 1, 3: 2, 7: 3, 15: 4, 31: 5, 63: 6}
MIC_KEYS = {
    ('step', 'up'): 0x12, ('step', 'down'): 0x02,
    ('volume', 'up'): 0x71, ('volume', 'down'): 0x61,
}


DUPLEX_LABELS = {0x20: 'DUP+', 0x30: 'DUP−'}
TONE_LABELS = {
    (0x04, False): 'T', (0x0e, False): 'TSQL', (0x09, False): 'DTCS',
    (0x06, True): 'TSQL-R', (0x01, True): 'DTCS-R',
}


def band_flags(primary, secondary):
    labels = []
    if primary is not None:
        if primary & 0x80:
            labels.append('MAIN')
        if primary & 0x40:
            labels.append('TX')
        if (duplex := DUPLEX_LABELS.get(primary & 0x30)):
            labels.append(duplex)
        reverse = secondary is not None and bool(secondary & 0x80)
        if (tone := TONE_LABELS.get((primary & 0x0f, reverse))):
            labels.append(tone)
    if secondary is not None:
        if secondary & 0x40:
            labels.append('BUSY')
        if (power := {0x10: 'MID', 0x20: 'LOW'}.get(secondary & 0x30)):
            labels.append(power)
        if secondary & 0x08:
            labels.append('NAR')
        if secondary & 0x04:
            labels.append('AM')
        if secondary & 0x02:
            labels.append('MR')
            if secondary & 0x01:
                labels.append('SKIP')
    return labels


class ConnectionPowerQuery:
    """F0 refreshes LCD and resets encoders; never send F1 or initialization."""
    REFRESH_SECONDS = 15
    RETRY_SECONDS = 8
    def __init__(self):
        self.reset()

    def reset(self):
        self.started = None
        self.next_poll = 0
        self.attempts = 0
        self.phase = 'waiting-network'
        self.confirmed_power = None
        self.confirmed_at = 0
        self.retry_at = 0
        self.last_probe_at = None
        self.handshake_at = None
        self.dial_pending = False
        self.dial_baseline_ready = False

    def probe_sent(self, now):
        self.last_probe_at = now
        self.handshake_at = None
        self.dial_pending = True
        self.dial_baseline_ready = False

    def handshake(self, payload, now):
        if payload != WakeHandshake.ANSWER:
            return False
        if not self.dial_pending and self.confirmed_power == 'on':
            # Another head may have initiated F0. Its body-side F1 invalidates
            # our previous count too; wait for the subsequent full LCD.
            self.sent(now)
        if self.dial_pending and now >= self.last_probe_at:
            self.handshake_at = now
            return True
        return False

    def take_dial_baseline(self):
        ready = self.dial_baseline_ready
        self.dial_baseline_ready = False
        return ready

    def sent(self, now):
        self.started = now
        self.phase = 'querying'
        self.attempts = 1
        self.next_poll = now + 1
        self.retry_at = 0
        self.probe_sent(now)

    def tick(self, now, send):
        if self.phase == 'confirmed':
            if self.dial_pending and self.confirmed_power == 'on':
                # A display alone confirms power, but only F1 followed by a fresh
                # complete display proves the F0 counter-reset handshake.
                if now - self.started >= 3.4:
                    self.dial_pending = False
                    return False
                if self.attempts < 3 and now >= self.next_poll:
                    send(6, WakeHandshake.PROBE)
                    self.probe_sent(now)
                    self.attempts += 1
                    self.next_poll = now + 1
                    return True
                return False
            if now - self.confirmed_at < self.REFRESH_SECONDS:
                return False
            self.started = None
        if self.phase == 'timeout':
            if now < self.retry_at:
                return False
            self.started = None
        if self.started is None:
            self.started = now
            self.phase = 'querying'
            self.attempts = 0
            self.next_poll = now
        if now - self.started >= 3.4:
            self.phase = 'timeout'
            self.retry_at = now + self.RETRY_SECONDS
            return False
        if self.attempts < 3 and now >= self.next_poll:
            send(6, WakeHandshake.PROBE)
            self.probe_sent(now)
            self.attempts += 1
            self.next_poll = now + 1
            return True
        return False

    def observe(self, power, last_display):
        if self.started is not None and last_display >= self.started and power in ('on', 'off'):
            self.phase = 'confirmed'
            self.confirmed_power = power
            self.confirmed_at = last_display
            if power == 'off':
                self.dial_pending = False
            elif (self.dial_pending and self.handshake_at is not None and
                  last_display >= self.handshake_at):
                self.dial_baseline_ready = True
                self.dial_pending = False


class WakeHandshake:
    PROBE = bytes.fromhex('fef0fd')
    ANSWER = bytes.fromhex('fef1fd')
    POLL = bytes.fromhex('fe0000fd')
    RELEASE = bytes.fromhex('fe16040000fd')

    def __init__(self, now, levels=None):
        self.levels = dict(STARTUP_LEVELS if levels is None else levels)
        registers = bytearray(STARTUP_PANEL[2:-1])
        for name, value in self.levels.items():
            registers[PANEL_LEVELS[name][0]] = value
        self.startup_panel = encode_control_bytes(0, registers)
        self.started = now
        self.next_probe = now
        self.last_answer = None
        self.snapshot_at = None
        self.pressed_at = None
        self.f1_at = None
        self.release_attempts = 0
        self.release_retry_at = 0
        self.release_error = False
        self.released = False
        self.snapshots = 0
        self.boot_seen = False
        self.poll_sent = False
        self.interrupted = False

    @property
    def needs_release(self):
        # Downlink F1 makes 260407 HOST inject its own power-pressed snapshot.
        # This obligation exists before our delayed STARTUP_PANEL is sent.
        return not self.released and (self.f1_at is not None or self.pressed_at is not None)

    @property
    def phase(self):
        if self.released or self.boot_seen:
            return 'waiting'
        return 'pressing' if self.pressed_at is not None else 'handshake'

    def observe(self, payload, now, send):
        if self.interrupted or payload not in (self.PROBE, self.ANSWER) or self.released or self.boot_seen:
            return
        if self.snapshot_at is not None or self.snapshots >= 4:
            return
        if self.last_answer is not None and now - self.last_answer < .09:
            return
        if self.pressed_at is not None and now - self.pressed_at > .5:
            return
        if self.f1_at is None:
            self.f1_at = now
        try:
            send(6, self.ANSWER)
        except OSError:
            # A failed local write is ambiguous; never abandon a possible press.
            self.interrupted = True
            raise
        self.last_answer = now
        self.snapshot_at = now + .031

    def tick(self, now, send):
        if (self.interrupted or now - self.started >= 14 or
                (self.boot_seen and self.pressed_at is None) or
                (self.f1_at is not None and self.pressed_at is None and now - self.f1_at >= 1.2)):
            self.snapshot_at = None
            self.release(send, now)
            return
        if self.pressed_at is None and self.snapshot_at is None and not self.boot_seen:
            if now - self.started < .55 and now >= self.next_probe:
                send(6, self.PROBE)
                self.next_probe = now + .01
            elif now - self.started >= .55 and not self.poll_sent:
                send(6, self.POLL)
                self.poll_sent = True
        if self.snapshot_at is not None and now >= self.snapshot_at:
            self.snapshot_at = None
            if not self.released and not self.boot_seen:
                if self.pressed_at is None:
                    self.pressed_at = now
                    self.next_probe = now + .1
                try:
                    send(6, self.startup_panel)
                except OSError:
                    self.interrupted = True
                    raise
                self.snapshots += 1
        if self.pressed_at is None:
            return
        if not self.released and now - self.pressed_at >= 1.2:
            self.release(send, now)
        if now >= self.next_probe:
            send(6, self.POLL)
            self.next_probe = now + .1

    def release(self, send, now=None):
        now = monotonic() if now is None else now
        if not self.needs_release or self.release_error or now < self.release_retry_at:
            return
        self.release_attempts += 1
        try:
            send(6, self.RELEASE)
        except OSError:
            self.release_retry_at = now + .07
            self.release_error = self.release_attempts >= 4
            raise
        self.released = True
        self.snapshot_at = None

    def close(self, send):
        # Stop owns the worker/socket until cleanup completes. No deferred timer
        # can send an old power release into a later power/PTT session.
        for attempt in range(4):
            if not self.needs_release:
                break
            try:
                send(6, self.RELEASE)
                self.released = True
            except OSError:
                if attempt < 3:
                    sleep(.07)

    def outcome(self, now, on):
        if self.needs_release:
            return None
        if on:
            return 'on'
        if self.pressed_at is None and not self.boot_seen and now - self.started >= 1.2:
            return 'no-handshake'
        if now - self.started >= 14:
            return 'no-display'
        return None


class DialSync:
    """Keep the worker receiving audio and display packets during calibration."""

    def __init__(self, cells, now):
        self.cells = cells
        self.original = [text_cells(cells, offset) for offset in (3, 17)]
        if (any(not frequency_candidate(raw) for raw in self.original) or
                cells[31] is None or cells[31] & 8 or
                any(cells[i] is None or cells[i + 1] is None for i in (14, 28))):
            raise ValueError('请退出菜单、扫描或频率输入，并解除锁定后再同步')
        self.flags = [(cells[i], cells[i + 1] & ~0x40) for i in (14, 28)]
        if sum(bool(cells[i] & 128) for i in (14, 28)) != 1:
            raise ValueError('等待完整的 MAIN 回显后再同步')
        for side, raw in enumerate(self.original):
            if raw[6] not in 'O0257 ' or not (
                    raw[7:10].isdigit() if self.flags[side][1] & 2 else raw[7:10] == '   '):
                raise ValueError('请停止扫描、退出菜单和频率输入后再同步')
        self.counts = [None, None]
        self.phase = '准备同步'
        self.error = None
        self.done = False
        self.cancelled = False
        self.deadline = now + 180
        self.next_at = now + .4
        self.steps = self.calibrate()

    def raw(self, side):
        return text_cells(self.cells, (3, 17)[side])

    @staticmethod
    def frequency(raw):
        if not frequency_candidate(raw) or raw[6] not in 'O0257 ':
            raise ValueError('频率回显不完整，同步已停止')
        return int(raw[:6].replace('O', '0')) * 1000 + {'2': 250, '5': 500, '7': 750}.get(raw[6], 0)

    def write(self, side, count):
        self.counts[side] = count & 255
        yield encode_control_bytes(0x10 + side, (count & 255,)), .7
        return self.raw(side)

    def key(self, value):
        offset, mask = KEYS[value]
        yield bytes((254, offset, mask, 253)), .18
        yield bytes((254, offset, 0, 253)), .5

    def restore(self, side, step):
        target = self.original[side]
        if self.raw(side) == target:
            return
        self.phase = ('左侧', '右侧')[side] + '恢复原频率／信道'
        if self.flags[side][1] & 2:
            current = self.raw(side)
            if not current[7:10].isdigit() or not target[7:10].isdigit():
                raise ValueError('信道回显无效，无法确认恢复位置')
            delta = int(target[7:10]) - int(current[7:10])
            direction = 1 if (delta > 0 and delta < 500) or delta < -500 else -1
            for _ in range(64):
                yield from self.write(side, self.counts[side] + direction)
                if self.raw(side) == target:
                    return
        elif target[6] in 'O0 ':
            main = next((i for i, offset in enumerate((14, 28)) if self.cells[offset] & 128), None)
            if main is None:
                raise ValueError('MAIN 状态不完整')
            try:
                if main != side:
                    yield from self.key(('left', 'right')[side] + '-main')
                    if not self.cells[(14, 28)[side]] & 128:
                        raise ValueError('MAIN 切换未确认')
                for digit in target[:6].replace('O', '0'):
                    code = HM207_KEYS[digit]
                    for delay, b, c in ((.065, 12, 72), (.095, 12, 8), (.35, 4, 8)):
                        yield bytes((254, 22, b, c, code, 253)), delay
                # Six digits complete frequency entry automatically.
                if self.raw(side) != target:
                    raise ValueError('键盘恢复频率未确认')
            finally:
                if main != side:
                    yield from self.key(('left', 'right')[main] + '-main')
            return
        elif step:
            for _ in range(8):
                difference = self.frequency(target) - self.frequency(self.raw(side))
                if difference == 0 and self.raw(side) == target:
                    return
                if difference % step:
                    raise ValueError('尾频与步进不匹配，无法确认恢复')
                change = max(-64, min(64, difference // step))
                yield from self.write(side, self.counts[side] + change)
            if self.raw(side) == target:
                return
        raise ValueError('未确认原频率／信道已恢复，请核对屏幕后操作')

    def calibrate(self):
        if [self.raw(i) for i in (0, 1)] != self.original:
            raise ValueError('屏幕正在变化，请先停止扫描再同步')
        for side in (0, 1):
            self.phase = ('左侧', '右侧')[side] + '验证计数'
            step = None
            try:
                anchor = yield from self.write(side, 128)
                up = yield from self.write(side, 129)
                if up == anchor:
                    raise ValueError('未收到单格调谐回显，请检查网络')
                if not self.flags[side][1] & 2:
                    step = self.frequency(up) - self.frequency(anchor)
                    if not 0 < step <= 100000:
                        raise ValueError('调谐步进回显异常')
                back = yield from self.write(side, 128)
                if back != anchor:
                    raise ValueError('正反调谐回显不一致')
                yield from self.restore(side, step)
                # Microphone entry must preserve the established baseline.
                self.phase = ('左侧', '右侧')[side] + '确认恢复'
                count = self.counts[side]
                yield from self.write(side, count)
                if self.raw(side) != self.original[side]:
                    raise ValueError('恢复频率后计数发生变化')
                yield from self.write(side, count + 1)
                yield from self.write(side, count)
                if self.raw(side) != self.original[side]:
                    raise ValueError('恢复后的单格验证失败')
            finally:
                if self.counts[side] is not None and not self.cancelled:
                    yield from self.restore(side, step)
        if (self.original != [self.raw(i) for i in (0, 1)] or
                self.flags != [(self.cells[i], self.cells[i + 1] & ~0x40) for i in (14, 28)]):
            raise ValueError('原工作状态发生变化，请核对屏幕')
        self.phase = '同步完成'

    def cancel(self):
        self.cancelled = True
        self.done = True
        self.steps.close()

    def tick(self, now, send, online, fresh, transmitting):
        if self.done:
            return
        if not online or not fresh or transmitting or now > self.deadline:
            self.error = '同步中断，请检查连接并核对原频率／信道'
            self.cancel()
            return
        if now < self.next_at:
            return
        try:
            payload, delay = next(self.steps)
            send(6, payload)
            self.next_at = now + delay
        except StopIteration:
            self.done = True
        except (OSError, ValueError) as error:
            self.error = str(error)
            self.done = True


class Ptt:
    def __init__(self, send, tx_limit=TX_LIMIT, *, on_audio=None):
        self.send = send
        self.on_audio = on_audio
        self.tx_limit = tx_limit
        self.owner = None
        self.session_id = None
        self.closed = deque(maxlen=256)
        self.releases = deque()
        self.audio = deque(maxlen=12)
        self.next_audio = 0
        self.last_stop = None
        self.confirmed = False

    def start(self, token, now):
        if self.owner or token in self.closed:
            raise ValueError('PTT 尚未就绪')
        self.releases.clear()
        self.last_stop = None
        self.confirmed = False
        self.owner = token
        self.session_id = sha256(token.encode()).hexdigest()
        self.deadline = now + LEASE
        self.limit = now + self.tx_limit
        self.next_audio = now
        try:
            for packet in PRESS:
                self.send(*packet)
        except OSError:
            self.stop(token, now)
            raise

    def feed(self, token, frames, now):
        self.tick(now)
        if self.owner != token:
            reason = self.last_stop[1] if self.last_stop and self.last_stop[0] == token else None
            detail = {'audio-timeout': f'音频上传中断超过 {LEASE:g} 秒',
                      'host-feedback-timeout': '机身回传超过 3 秒未到达',
                      'nrl-offline': 'NRL 连接中断', 'tx-limit': '达到连续发射时限'}.get(reason)
            raise ValueError(f'PTT 已释放（{detail}），请重新按下' if detail else 'PTT 已释放，请重新按下')
        self.deadline = min(now + LEASE, self.limit)
        self.audio.extend(frames)

    def stop(self, token, now, reason='released'):
        self.closed.append(token)
        if token != self.owner:
            return
        self.last_stop = (token, reason)
        self.owner = None
        self.session_id = None
        self.audio.clear()
        self.releases.extend(now + delay for delay in RELEASE_DELAYS)
        self.tick(now)

    def tick(self, now):
        if self.owner and now >= self.deadline:
            self.stop(self.owner, now, 'tx-limit' if now >= self.limit else 'audio-timeout')
        while self.releases and self.releases[0] <= now:
            self.releases.popleft()
            for packet in RELEASE:
                try:
                    self.send(*packet)
                except OSError:
                    pass
        if self.owner and self.audio and now >= self.next_audio:
            frame = self.audio.popleft()
            self.send(1, frame, 4)
            if self.on_audio is not None:
                self.on_audio((self.session_id, frame))
            self.next_audio = max(self.next_audio + .0125, now + .010)

    def close(self):
        if self.owner:
            self.stop(self.owner, monotonic())
        while self.releases:
            sleep(max(0, self.releases[0] - monotonic()))
            self.tick(monotonic())


def empty_snapshot(allow_tx=False):
    return {
        'online': False, 'lcd': ['??????????'] * 2, 'tx': False, 'power': 'unknown',
        'busy': False, 'host_fresh': False, 'readback_stale': False, 'power_query': 'waiting-network', 'power_confirmed': False, 'power_query_attempts': 0, 'power_query_retry_in': None, 'tx_confirmed': False, 'tx_enabled': allow_tx, 'tx_releasing': False, 'tx_session': None,
        'meter': [None, None], 'meter_bytes': [None, None], 'flags': [[], []], 'volume_targets': {}, 'sql_targets': {},
        'dial_ready': False, 'locked': None, 'wake_phase': None, 'wake_result': None,
        'power_readback_revision': 0, 'power_off_requested': False,
    }


class AudioListeners:
    def __init__(self):
        self.lock = Lock()
        self.queues = set()

    def subscribe(self):
        queue = Queue(maxsize=24)
        with self.lock:
            self.queues.add(queue)
        return queue

    def unsubscribe(self, queue):
        with self.lock:
            self.queues.discard(queue)

    def publish(self, frame):
        with self.lock:
            for queue in self.queues:
                try:
                    queue.put_nowait(frame)
                except Full:
                    try:
                        queue.get_nowait()
                    except Empty:
                        pass
                    queue.put_nowait(frame)


class PanelRelease(bytes):
    """A release belongs to one input generation, never a later key press."""
    def __new__(cls, offset, generation):
        value = super().__new__(cls, (0xfe, offset, 0, 0xfd))
        value.offset, value.generation = offset, generation
        return value


class PanelKeyState:
    RETRY_DELAY = .07
    MAX_ATTEMPTS = 4
    ERROR = '面板按键松开未成功发送，请先直接脱网再重新联网；已暂停新的操作'

    def __init__(self):
        self.generation = 0
        self.down = {}
        self.retries = {}
        self.error = None

    def begin(self):
        if self.down:
            raise ValueError(self.error or '面板按键正在松开，请稍候')
        # Runs on the same worker as tick: no old retry can race a new command.
        self.generation += 1
        self.retries.clear()

    def press(self, offset):
        self.down[offset] = self.generation
        return PanelRelease(offset, self.generation)

    def release(self, payload, now, send):
        if (payload.generation != self.generation or
                self.down.get(payload.offset) != payload.generation):
            return
        self._attempt(payload, now, send, 1)

    def _attempt(self, payload, now, send, attempt):
        try:
            send(6, bytes(payload))
        except OSError:
            if attempt < self.MAX_ATTEMPTS:
                self.retries[payload.offset] = (now + self.RETRY_DELAY, payload, attempt + 1, False)
            else:
                self.retries.pop(payload.offset, None)
                self.error = self.ERROR
            return
        self.down.pop(payload.offset, None)
        self.error = None
        # One extra release after a successful local write. A new operation
        # cancels this optional copy before sending any new press/knob/PTT.
        self.retries[payload.offset] = (now + self.RETRY_DELAY, payload, 0, True)

    def tick(self, now, send):
        for offset, (due, payload, attempt, optional) in list(self.retries.items()):
            if payload.generation != self.generation:
                self.retries.pop(offset, None)
            elif now >= due:
                self.retries.pop(offset, None)
                if optional:
                    try:
                        send(6, bytes(payload))
                    except OSError:
                        pass
                elif self.down.get(offset) == payload.generation:
                    self._attempt(payload, now, send, attempt)

    def send_sync(self, kind, payload, now, send):
        # Calibration also uses ordinary MAIN keys. Track those presses without
        # changing its existing frame cadence or replaying any calibration step.
        if kind == 6 and len(payload) == 4 and payload[0] == 0xfe and payload[1] in (0x0e, 0x0f):
            if payload[2] == 0:
                self.release(PanelRelease(payload[1], self.generation), now, send)
                return
            self.begin()
            release = self.press(payload[1])
            try:
                send(kind, payload)
            except OSError:
                self.release(release, now, send)
                raise
        else:
            self.begin()
            send(kind, payload)

    def close(self, send):
        # Only release keys this bridge still owns; do not blank both groups
        # unconditionally or replay presses/normal commands during shutdown.
        targets = dict(self.down)
        for _, payload, _, optional in self.retries.values():
            if optional and payload.generation == self.generation:
                targets[payload.offset] = payload.generation
        self.retries.clear()
        for offset, generation in targets.items():
            payload = PanelRelease(offset, generation)
            for attempt in range(self.MAX_ATTEMPTS):
                try:
                    send(6, bytes(payload))
                    self.down.pop(offset, None)
                    break
                except OSError:
                    if attempt + 1 < self.MAX_ATTEMPTS:
                        sleep(self.RETRY_DELAY)


class LiveHead:
    def __init__(self, address, allow_tx=False, *, identity, host_ssid, tx_limit=TX_LIMIT, recorder=None):
        self.address = address
        self.identity = identity
        self.host_ssid = host_ssid
        self.tx_limit = tx_limit
        self.recorder = recorder
        self.allow_tx = allow_tx
        self.panel_keys = PanelKeyState()
        self.requests = Queue(maxsize=16)
        self.audio = AudioListeners()
        self.tx_audio = AudioListeners()
        self.tx_recording_frequencies = ()
        self.stop_event = Event()
        self.volume_targets = {}
        self.sql_targets = {}
        self.dial_counts = None
        self.dial_sync = None
        self.dial_sync_result = None
        self.wake = None
        self.wake_result = None
        self.last_power_off = None
        self.last_power_off_revision = 0
        self.power_readback_revision = 0
        self.snapshot = empty_snapshot(allow_tx)
        self.worker = Thread(target=self.run, daemon=True)
        self.worker.start()

    def request(self, action, value):
        reply = Queue(maxsize=1)
        try:
            self.requests.put_nowait((monotonic(), action, value, reply))
            return reply.get(timeout=.8)
        except (Empty, Full):
            return '控制连接繁忙'

    def close(self):
        self.stop_event.set()
        self.worker.join(timeout=2)
        return not self.worker.is_alive()

    def sent_audio(self, item):
        self.tx_audio.publish(item)
        if self.recorder and self.recorder.enabled:
            self.recorder.submit_tx(self.tx_recording_frequencies, item[1])

    def run(self):
        with NrlEndpoint(self.address, self.identity, self.host_ssid) as endpoint:
            endpoint.socket.settimeout(.002)
            ptt = Ptt(endpoint.send, self.tx_limit, on_audio=self.sent_audio)
            try:
                self.loop(endpoint, ptt)
            finally:
                try:
                    if self.wake is not None:
                        self.wake.close(endpoint.send)
                except OSError:
                    pass
                try:
                    self.panel_keys.close(endpoint.send)
                finally:
                    ptt.close()
                if self.dial_sync is not None:
                    self.dial_sync.cancel()
                if self.recorder:
                    self.recorder.submit(())

    def loop(self, endpoint, ptt):
        next_beat = next_display_poll = next_tx_poll = last_display = last_host = 0
        last_complete_display = 0
        was_online = False
        pending_power = None
        power_query = ConnectionPowerQuery()
        cells = [None] * 32
        scheduled = deque()
        was_on = False
        tx_seen = [0., 0.]
        while not self.stop_event.is_set():
            now = monotonic()
            packet = None
            try:
                if ptt.owner and (not endpoint.online or
                                  (not ptt.confirmed and now - last_host >= HOST_FRESH_TIMEOUT)):
                    ptt.stop(ptt.owner, now, 'nrl-offline' if not endpoint.online else 'host-feedback-timeout')
                ptt.tick(now)
                self.panel_keys.tick(now, endpoint.send)
                if now >= next_beat:
                    next_beat = now + 2
                    endpoint.heartbeat(4 if ptt.owner else 0)
                if not endpoint.online:
                    power_query.reset()
                    self.dial_counts = None
                    if was_online:
                        cells = [None] * 32
                        last_complete_display = last_display = last_host = 0
                        was_on = False
                elif (not scheduled and not self.panel_keys.down and not pending_power and self.wake is None and self.dial_sync is None
                      and not ptt.owner and not ptt.releases):
                    if power_query.tick(now, endpoint.send):
                        self._last_status_sync = now
                        self.dial_counts = None
                    elif (power_query.phase == 'confirmed' and was_on and now >= next_display_poll
                          and now - last_host >= DISPLAY_POLL_INTERVAL):
                        next_display_poll = now + DISPLAY_POLL_INTERVAL
                        endpoint.send(6, WakeHandshake.POLL)
                was_online = endpoint.online
                # Until this press receives an actual TX patch, query readback
                # before the confirmation deadline, retaining NRL transmit status.
                if ptt.owner and not ptt.confirmed and endpoint.online and now - last_host >= 1 and now >= next_tx_poll:
                    next_tx_poll = now + 1
                    endpoint.send(6, WakeHandshake.POLL, 4)
                if scheduled and scheduled[0][0] <= now:
                    _, payload = scheduled.popleft()
                    if isinstance(payload, PanelRelease):
                        self.panel_keys.release(payload, now, endpoint.send)
                    else:
                        endpoint.send(6, payload)
                if self.wake is not None:
                    if not endpoint.online:
                        self.wake.interrupted = True
                    self.wake.tick(now, endpoint.send)
                packet = endpoint.receive()
                if packet:
                    last_host = now
                if packet and packet.kind == 6:
                    if power_query.handshake(packet.payload, now):
                        self.dial_counts = None
                    frame = decode_patch(packet.payload.hex(), 32)
                    if frame and frame['kind'] == 'patch':
                        apply_patch(cells, frame)
                        if frame['offset'] <= 3 and frame['offset'] + len(frame['data']) >= 27:
                            self.power_readback_revision += 1
                            last_complete_display = now
                        for side, offset in enumerate((0x0e, 0x1c)):
                            if frame['offset'] <= offset < frame['offset'] + len(frame['data']) and cells[offset] & 0x40:
                                tx_seen[side] = now
                                if ptt.owner:
                                    ptt.confirmed = True
                        last_display = now
                        if self.wake is not None:
                            display = [text_cells(cells, offset) for offset in (3, 17)]
                            self.wake.boot_seen |= any('ICOM' in text or frequency_candidate(text) for text in display)
                    if self.wake is not None and endpoint.online:
                        self.wake.observe(packet.payload, now, endpoint.send)
                if packet and packet.kind == 1 and not ptt.owner:
                    self.audio.publish(packet.payload)
            except OSError:
                if ptt.owner:
                    ptt.stop(ptt.owner, now)
                self.stop_event.wait(.02)
            lcd = [text_cells(cells, offset) for offset in (3, 17)]
            power = 'unknown'
            if not endpoint.online:
                was_on = False
            elif last_display and lcd == [' ' * 10] * 2:
                power = 'off'
                was_on = False
            elif last_display and (was_on or any(frequency_candidate(text) for text in lcd) or
                    all('?' not in text for text in lcd) and any(text.strip() for text in lcd)):
                power = 'on'
                was_on = True
            power_query.observe(power, last_complete_display)
            if power_query.take_dial_baseline():
                self.dial_counts = [0, 0]
            power = power_query.confirmed_power if endpoint.online and power_query.confirmed_power else 'unknown'
            # The radio may emit only changes even while idle polls are delivered.
            # Keep the last confirmed display; silence is neither off nor a new
            # confirmation. Heartbeat loss still resets the connection query, and
            # host_fresh remains independent for PTT and safe power operations.
            readback_stale = bool(endpoint.online and power_query.confirmed_power and
                                  (power_query.phase == 'timeout' or now - last_display >= 30))
            host_fresh = now - last_host < HOST_FRESH_TIMEOUT
            if pending_power and not scheduled:
                target, deadline = pending_power
                if power == target or now >= deadline:
                    pending_power = None
            if self.wake is not None:
                wake_result = self.wake.outcome(now, power == 'on')
                if wake_result is not None:
                    if not self.wake.needs_release:
                        if wake_result == 'on' and self.wake.pressed_at is not None and not self.wake.interrupted:
                            self.dial_counts = [0, 0]
                            self.volume_targets.update({name: self.wake.levels[name] for name in VOLUME_FIELDS})
                            self.sql_targets.update({name: self.wake.levels[name] for name in SQL_FIELDS})
                        self.wake_result = wake_result
                        self.wake = None
            if power == 'off' or not endpoint.online:
                self.volume_targets.clear()
                self.sql_targets.clear()
                self.dial_counts = None
                cells[0x1f] = None
                self.dial_sync_result = None
            if self.dial_sync is not None:
                self.dial_sync.tick(now, lambda kind, payload: self.panel_keys.send_sync(kind, payload, now, endpoint.send), endpoint.online, host_fresh and power == 'on',
                                    bool(ptt.owner) or any(cells[i] is not None and cells[i] & 64 for i in (14, 28)))
                if self.dial_sync.done:
                    self.dial_sync_result = self.dial_sync.error or 'ok'
                    self.dial_counts = None if self.dial_sync.error else self.dial_sync.counts.copy()
                    self.dial_sync = None
            meter_bytes = [cells[offset:offset + 3] if host_fresh and power == 'on' else None
                           for offset in (0x0d, 0x1b)]
            meter = [METER_LEVELS.get(cells[offset]) if host_fresh and power != 'off' else None
                     for offset in (0x0d, 0x1b)]
            flags = [band_flags(cells[offset], cells[offset + 1])
                     if endpoint.online and power == 'on' else []
                     for offset in (0x0e, 0x1c)]
            if readback_stale:
                flags = [[label for label in labels if label != 'BUSY' and
                          (label != 'TX' or ptt.owner and ptt.confirmed)] for labels in flags]
            if endpoint.online and power != 'off':
                for side, labels in enumerate(flags):
                    if now - tx_seen[side] < .35 and 'TX' not in labels:
                        labels.append('TX')
            if self.recorder and self.recorder.enabled and not ptt.owner:
                frequencies = receive_frequencies(cells) if host_fresh and power == 'on' and not ptt.owner else ()
                audio = packet.payload if packet and packet.kind == 1 and not ptt.owner else None
                if audio is not None and all(code in (0x55, 0xd5) for code in audio):
                    audio = None
                self.recorder.submit(frequencies, audio)
            lock_bits = cells[0x1f] if endpoint.online and power == 'on' else None
            locked = bool(lock_bits & 0x08) if lock_bits is not None else None
            self.snapshot = {'online': endpoint.online, 'lcd': lcd, 'power': power,
                             'network_metrics': getattr(endpoint, 'network_metrics', {}).copy(),
                             'meter': meter, 'meter_bytes': meter_bytes, 'flags': flags, 'locked': locked, 'dial_ready': self.dial_counts is not None, 'volume_targets': self.volume_targets.copy(),
                             'sql_targets': self.sql_targets.copy(),
                             'wake_phase': self.wake.phase if self.wake else None, 'wake_result': self.wake_result,
                             'dial_sync_phase': (self.dial_sync.phase if self.dial_sync and power == 'on' else
                                 '等待调谐计数确认' if power == 'on' and power_query.dial_pending else None), 'dial_sync_result': self.dial_sync_result,
                             'key_release_error': self.panel_keys.error or (
                                 '电源按键松开未成功发送，请先直接脱网再重新联网；已暂停新的操作'
                                 if self.wake and self.wake.release_error else None),
                             'busy': bool(scheduled or pending_power or self.wake or self.dial_sync or self.panel_keys.down), 'tx': bool(ptt.owner),
                             'host_fresh': host_fresh, 'readback_stale': readback_stale, 'power_query': power_query.phase, 'tx_confirmed': bool(ptt.owner and ptt.confirmed), 'tx_enabled': self.allow_tx,
                             'power_confirmed': power_query.phase == 'confirmed', 'power_query_attempts': power_query.attempts,
                             'power_query_retry_in': max(0, round(power_query.retry_at - now, 1)) if power_query.phase == 'timeout' else None,
                             'power_readback_revision': self.power_readback_revision,
                             'power_off_requested': self.last_power_off is not None and now - self.last_power_off < 30 and self.power_readback_revision <= self.last_power_off_revision and power != 'off',
                             'tx_releasing': bool(ptt.releases), 'tx_session': ptt.session_id,
                             'tx_end_reason': ptt.last_stop[1] if ptt.last_stop else None}
            try:
                queued, action, value, reply = self.requests.get_nowait()
            except Empty:
                continue
            try:
                if now - queued > .25 and action != 'tx-stop':
                    raise ValueError('操作已过期')
                if (pending_power or self.wake is not None or self.dial_sync is not None) and action != 'tx-stop':
                    raise ValueError('正在同步调谐计数' if self.dial_sync else '等待机身电源回传')
                if action == 'dial-sync':
                    if (value != 'start' or power != 'on' or not endpoint.online or not host_fresh or
                            scheduled or ptt.owner or ptt.releases or
                            any(cells[i] is not None and cells[i] & 64 for i in (14, 28))):
                        raise ValueError('机身正在操作或状态未同步，请稍后再同步旋钮')
                    self.dial_sync = DialSync(cells, now)
                    self.dial_counts = None
                    self.dial_sync_result = None
                else:
                    status_sent = self.act(action, value, now, endpoint, ptt, scheduled, power, host_fresh)
                    if status_sent and action in ('display-poll', 'ptt-sync'):
                        power_query.sent(monotonic())
                        self.dial_counts = None
                if action in ('power', 'power-off-safe') and value in ('off', 'recover-off') and scheduled:
                    pending_power = ('off', now + 10)
                reply.put_nowait(None)
            except (OSError, ValueError) as error:
                reply.put_nowait(str(error))

    def act(self, action, value, now, endpoint, ptt, scheduled, power, host_fresh):
        if not hasattr(self, 'panel_keys'):
            self.panel_keys = PanelKeyState()
        if action == 'tx-stop':
            ptt.stop(value, now)
            return
        if not endpoint.online:
            raise ValueError('NRL 心跳尚未确认')
        if action == 'tx-audio':
            token, frames = value
            ptt.feed(token, frames, now)
            return
        if action == 'display-poll' and value in ('power', 'on-sync', 'status'):
            if scheduled or ptt.owner or ptt.releases or self.wake is not None or self.dial_sync is not None:
                raise ValueError('机身正在操作，请稍后确认电源状态')
            if value != 'power' and now - getattr(self, '_last_status_sync', -100) < 1:
                return False  # Coalesce simultaneous page refreshes.
            endpoint.send(6, WakeHandshake.PROBE)
            self._last_status_sync = now
            return True
        if action == 'power-off-safe' and value == 'off':
            if power == 'off':
                return
            last_off = getattr(self, 'last_power_off', None)
            if last_off is not None and now - last_off < 30 and getattr(self, 'power_readback_revision', 0) <= getattr(self, 'last_power_off_revision', 0):
                raise ValueError('刚刚已发送关机指令，未重复发送电源指令；请等关机回显或直接脱网')
            action = 'power'
        if action == 'ptt-sync':
            if not self.allow_tx or power != 'on' or scheduled or ptt.owner:
                raise ValueError('机身暂时无法查询状态，请稍后重新按住 PTT')
            if not host_fresh:
                if now - getattr(self, '_last_status_sync', -100) >= 1:
                    endpoint.send(6, WakeHandshake.PROBE)
                    self._last_status_sync = now
                    return True
            return
        if self.panel_keys.down:
            raise ValueError(self.panel_keys.error or '面板按键正在松开，请稍候')
        if scheduled or ptt.owner or (ptt.releases and action != 'tx-start'):
            raise ValueError('机头正在处理上一条操作')
        if action in ('key', 'key-hold', 'dial', 'mic', 'step', 'volume', 'power', 'power-on-levels', 'tx-start') or action in PANEL_LEVELS:
            self.panel_keys.begin()
        if action == 'tx-start':
            if not self.allow_tx or power != 'on' or not host_fresh:
                raise ValueError('实机发射未启用或机身状态未同步')
            routes = transmit_frequencies(getattr(self, 'snapshot', {}))
            ptt.start(value, now)
            self.tx_recording_frequencies = routes
            return
        if action in ('key', 'key-hold') and value in KEYS and power == 'on':
            offset, mask = KEYS[value]
            release = self.panel_keys.press(offset)
            try:
                endpoint.send_control(bytes((0xfe, offset, mask, 0xfd)))
            except OSError:
                scheduled.append((now, release))
                raise
            duration = 1.2 if action == 'key-hold' else .18
            scheduled.append((now + duration, release))
        elif action == 'dial' and value in DIAL_STEPS and power == 'on':
            if self.dial_counts is None:
                if getattr(self, 'snapshot', {}).get('dial_sync_phase'):
                    raise ValueError('正在同步调谐计数，请稍候再转动旋钮')
                raise ValueError('调谐旋钮未同步，请在面板点击「一键关机再开」恢复')
            side, direction = DIAL_STEPS[value]
            count = (self.dial_counts[side] + direction) & 0xff
            endpoint.send_control(encode_control_bytes(0x10 + side, (count,)))
            self.dial_counts[side] = count
        elif action in PANEL_LEVELS and power == 'on':
            offset, maximum = PANEL_LEVELS[action]
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError('旋钮设定超出范围')
            endpoint.send_control(encode_control_bytes(offset, (value,)))
            targets = self.volume_targets if action in VOLUME_FIELDS else self.sql_targets
            targets[action] = value
        elif power == 'on' and ((action == 'mic' and value in HM207_KEYS) or (action, value) in MIC_KEYS):
            code = HM207_KEYS[value] if action == 'mic' else MIC_KEYS[action, value]
            for delay, b, c in ((0, 0x0c, 0x48), (.065, 0x0c, 8), (.16, 4, 8)):
                scheduled.append((now + delay, bytes((0xfe, 0x16, b, c, code, 0xfd))))
        elif action == 'power-on-levels' or (action == 'power' and value == 'on'):
            if action == 'power-on-levels':
                validate_startup_levels(value)
            if power != 'on':
                self.last_power_off = None
                self.wake_result = None
                self.wake = WakeHandshake(now, value if action == 'power-on-levels' else None)
        elif action == 'power' and value in ('off', 'recover-off'):
            if value == 'recover-off' and (power != 'unknown' or not host_fresh):
                raise ValueError('仅在机身在线且显示未同步时恢复关机')
            if value == 'off' and power == 'off':
                return
            if value == 'off' and power != 'on':
                raise ValueError('需确认机身已开机才能关机')
            self.wake_result = None
            self.last_power_off = now
            self.last_power_off_revision = getattr(self, 'power_readback_revision', 0)
            scheduled.extend(((now, bytes.fromhex('fe16440000fd')),
                              (now + 1.2, WakeHandshake.RELEASE)))
        else:
            raise ValueError('操作未确认或机身状态未同步')
