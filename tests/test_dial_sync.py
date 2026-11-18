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


class AutomaticDialSyncTests(unittest.TestCase):
    def head(self):
        head = object.__new__(LiveHead)
        head.dial_counts = None
        head.dial_sync = None
        head.dial_sync_result = None
        head.dial_sync_wait = None
        head.auto_sync_candidate = None
        return head

    def test_requires_stable_display_before_starting(self):
        head, radio = self.head(), Radio(memory=True)
        head.auto_sync(radio.cells, 0, True)
        head.auto_sync(radio.cells, .4, True)
        self.assertIsNone(head.dial_sync)
        radio.channel[0] += 1
        radio.paint()
        head.auto_sync(radio.cells, .5, True)
        head.auto_sync(radio.cells, 1, True)
        self.assertIsNone(head.dial_sync)
        head.auto_sync(radio.cells, 1.4, True)
        self.assertIsInstance(head.dial_sync, DialSync)

    def test_does_not_retry_failed_sync_or_run_during_tx(self):
        head, radio = self.head(), Radio(memory=True)
        head.auto_sync(radio.cells, 0, False)
        head.auto_sync(radio.cells, 2, False)
        self.assertIsNone(head.dial_sync)
        head.dial_sync_result = 'failed'
        head.auto_sync(radio.cells, 3, True)
        head.auto_sync(radio.cells, 4, True)
        self.assertIsNone(head.dial_sync)

    def test_locked_panel_waits_for_unlock(self):
        head, radio = self.head(), Radio(memory=True)
        radio.cells[31] = 8
        head.auto_sync(radio.cells, 0, True)
        head.auto_sync(radio.cells, 2, True)
        self.assertIsNone(head.dial_sync)
        radio.cells[31] = 0
        head.auto_sync(radio.cells, 3, True)
        head.auto_sync(radio.cells, 4, True)
        self.assertIsInstance(head.dial_sync, DialSync)
