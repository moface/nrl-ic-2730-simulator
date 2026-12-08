import unittest

from softhead.lcd import decode_patch, text_cells
from softhead.live_head import DialSync, HM207_KEYS, KEYS, LiveHead


class Radio:
    def __init__(self, memory):
        self.cells = [0] * 32
        self.counts = [0, 47]
        self.frequency = [436525000, 438500000]
        self.channel = [1, 4]
        self.channels = [(1, 438500000), (2, 145100000), (3, 434500000),
                         (67, 439575000), (68, 439525000), (72, 438575000)]
        self.memory = memory
        self.main = 1
        self.step = 5000
        self.digits = ''
        self.calls = []
        self.drop_up = False
        self.paint()

    def paint(self):
        for side, offset in enumerate((3, 17)):
            channel, hz = self.channels[self.channel[side]] if self.memory else (None, self.frequency[side])
            frequency = f'{hz // 1000:06d}'.replace('0', 'O')
            fine = {0: 'O', 250: '2', 500: '5', 750: '7'}[hz % 1000]
            text = frequency + fine + (f'{channel:03d}' if channel else '   ')
            self.cells[offset:offset + 10] = text.encode()
            self.cells[(14, 28)[side]] = 128 if self.main == side else 0
            self.cells[(15, 29)[side]] = (2 if self.memory else 0) | (32 if self.main == side else 0)

    def send(self, kind, payload):
        self.calls.append(payload)
        frame = decode_patch(payload.hex(), 26)
        offset, data = frame['offset'], frame['data']
        if offset in (16, 17):
            side = offset - 16
            value = data[0]
            if value == 129 and self.drop_up:
                self.drop_up = False
                return
            delta = (value - self.counts[side] + 128) % 256 - 128
            self.counts[side] = value
            if self.memory:
                if delta:
                    self.channel[side] = (self.channel[side] + (1 if delta > 0 else -1)) % len(self.channels)
            else:
                self.frequency[side] += max(-100, min(100, delta)) * self.step
        elif offset == 15 and data[0]:
            self.main = 0 if data[0] == KEYS['left-main'][1] else 1
        elif offset == 22 and data[:2] == [12, 72]:
            key = next(key for key, code in HM207_KEYS.items() if code == data[2])
            if key.isdigit():
                self.digits += key
                if len(self.digits) == 6:
                    self.frequency[self.main] = int(self.digits) * 1000
                    self.digits = ''
        self.paint()


class DialSyncTests(unittest.TestCase):
    def run_sync(self, radio):
        original = radio.cells.copy()
        sync = DialSync(radio.cells, 0)
        now = 0
        while not sync.done and now <= 181:
            sync.tick(now, radio.send, True, True, False)
            now += .05
        self.assertTrue(sync.done)
        self.assertEqual(radio.cells, original)
        return sync

    def test_mr_restores_gapped_channel_numbers(self):
        sync = self.run_sync(Radio(memory=True))
        self.assertIsNone(sync.error)
        self.assertTrue(all(count is not None for count in sync.counts))

    def test_vfo_restores_large_initial_jump_via_keypad(self):
        radio = Radio(memory=False)
        sync = self.run_sync(radio)
        self.assertIsNone(sync.error)
        self.assertEqual(radio.main, 1)
        self.assertEqual(radio.frequency, [436525000, 438500000])

    def test_fine_frequency_restores_with_counter_steps(self):
        radio = Radio(memory=False)
        radio.frequency = [436106250, 438006250]
        radio.step = 6250
        radio.paint()
        sync = self.run_sync(radio)
        self.assertIsNone(sync.error)
        self.assertEqual(radio.frequency, [436106250, 438006250])

    def test_missing_step_does_not_report_success(self):
        radio = Radio(memory=False)
        radio.drop_up = True
        sync = self.run_sync(radio)
        self.assertIsNotNone(sync.error)

    def test_disconnect_cancels_without_further_writes(self):
        radio = Radio(memory=False)
        sync = DialSync(radio.cells, 0)
        sync.tick(1, radio.send, True, True, False)
        count = len(radio.calls)
        sync.tick(2, radio.send, False, False, False)
        sync.tick(3, radio.send, True, True, False)
        self.assertTrue(sync.done)
        self.assertIsNotNone(sync.error)
        self.assertEqual(len(radio.calls), count)


class PassiveDialCountTests(unittest.TestCase):
    def run_passive(self, scanning=False, operation=None):
        from queue import Queue
        from threading import Event
        from types import SimpleNamespace
        from unittest.mock import patch
        from softhead.live_head import Ptt, WakeHandshake, empty_snapshot

        head = object.__new__(LiveHead)
        from softhead.live_head import PanelKeyState
        head.panel_keys = PanelKeyState()
        head.stop_event = Event()
        head.requests = Queue()
        head.audio = SimpleNamespace(publish=lambda frame: None)
        head.volume_targets, head.sql_targets = {}, {}
        head.dial_counts = head.dial_sync = head.dial_sync_result = None
        head.wake = head.wake_result = None
        head.last_power_off = None
        head.last_power_off_revision = head.power_readback_revision = 0
        head.recorder = None
        head.allow_tx = False
        head.snapshot = empty_snapshot()
        radio = Radio(memory=False)
        reply = Queue()

        class Endpoint:
            online = True
            now = 10.
            sent = []
            submitted = False

            def heartbeat(self, status): pass

            def send(self, kind, payload, *args): self.sent.append(payload)

            def send_control(self, payload): self.send(6, payload)

            def receive(self):
                self.now += .05
                if scanning:
                    radio.frequency[0] += 5000
                    radio.paint()
                if operation and self.now > 11 and not self.submitted:
                    head.requests.put((self.now, *operation, reply))
                    self.submitted = True
                if self.now >= 14: head.stop_event.set()
                return SimpleNamespace(kind=6, payload=bytes([254, 0, *radio.cells, 253]))

        endpoint = Endpoint()
        with patch('softhead.live_head.monotonic', side_effect=lambda: endpoint.now):
            head.loop(endpoint, Ptt(endpoint.send))
        return head, endpoint.sent, reply

    def test_stable_and_scanning_displays_never_start_automatic_probe(self):
        from softhead.live_head import WakeHandshake
        for scanning in (False, True):
            with self.subTest(scanning=scanning):
                head, sent, _ = self.run_passive(scanning)
                self.assertEqual(head.snapshot['power'], 'on')
                self.assertFalse(head.snapshot['dial_ready'])
                self.assertFalse(head.snapshot['busy'])
                self.assertIsNone(head.snapshot['dial_sync_phase'])
                self.assertTrue(all(frame in (WakeHandshake.PROBE, WakeHandshake.POLL) for frame in sent))

    def test_missing_dial_count_does_not_block_volume_but_blocks_dial(self):
        head, _, reply = self.run_passive(operation=('volume-left', 17))
        self.assertIsNone(reply.get_nowait())
        self.assertEqual(head.volume_targets['volume-left'], 17)
        head, sent, reply = self.run_passive(operation=('dial', 'left-up'))
        self.assertIn('正在同步调谐计数', reply.get_nowait())
        with self.assertRaisesRegex(ValueError, '一键关机再开'):
            from types import SimpleNamespace
            from softhead.live_head import Ptt
            head.act('dial', 'left-up', 15, SimpleNamespace(online=True), Ptt(lambda *args: None), [], 'on', True)
        self.assertTrue(all(frame[1] not in (16, 17) for frame in sent))
