"""Exercise the real head loop through quiet periods, with a simulated clock."""
import unittest
from queue import Queue
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from softhead.live_head import PanelKeyState, LiveHead, Ptt, WakeHandshake, empty_snapshot


class IdleReadbackTests(unittest.TestCase):
    def simulate(self, initially_off=False, blank_at=None, disconnect_at=None):
        head = object.__new__(LiveHead); head.panel_keys = PanelKeyState()
        head.stop_event, head.requests, head.audio = Event(), Queue(), Mock()
        head.volume_targets, head.sql_targets = {}, {}
        head.dial_counts, head.dial_sync, head.dial_sync_result = [0, 0], None, None
        head.wake = head.wake_result = head.last_power_off = None
        head.last_power_off_revision = head.power_readback_revision = 0
        head.recorder, head.allow_tx, head.snapshot = None, True, empty_snapshot()
        lit = bytes.fromhex('fe0000000434333834354f4f3030323ff4424034333833314f4f3030380000024000fd')
        cells = [0] * 32
        cells[3:13] = cells[17:27] = b' ' * 10
        blank = bytes([254, 0, *cells, 253])
        samples, polls = [], []

        class Endpoint:
            now = 10.
            first = True
            blank_sent = False

            @property
            def online(self):
                return not (disconnect_at is not None and disconnect_at <= self.now < disconnect_at + 8)

            def heartbeat(self, status): pass

            def send(self, kind, payload, *args):
                if payload == WakeHandshake.PROBE: polls.append(self.now)

            def receive(self):
                samples.append((self.now, dict(head.snapshot)))
                self.now += .25
                if self.now > 110: head.stop_event.set()
                if self.first:
                    self.first = False
                    return SimpleNamespace(kind=6, payload=blank if initially_off else lit)
                if blank_at is not None and self.now >= blank_at and not self.blank_sent:
                    self.blank_sent = True
                    return SimpleNamespace(kind=6, payload=blank)
                return None

        endpoint = Endpoint()
        with patch('softhead.live_head.monotonic', side_effect=lambda: endpoint.now):
            head.loop(endpoint, Ptt(endpoint.send))
        return head, samples, polls

    def test_quiet_radio_keeps_display_and_listening_ready_beyond_thirty_seconds(self):
        head, samples, polls = self.simulate()
        quiet = [s for t, s in samples if 45 < t < 95]
        self.assertTrue(quiet)
        self.assertTrue(all(s['online'] and s['power'] == 'on' for s in quiet))
        self.assertTrue(all(s['readback_stale'] and not s['host_fresh'] for s in quiet))
        self.assertTrue(all(not s['dial_ready'] for s in quiet))  # No F1: never invent the reset baseline.
        self.assertTrue(all('MAIN' in s['flags'][0] for s in quiet))
        self.assertTrue(all(not any(x in side for x in ('TX', 'BUSY')) for s in quiet for side in s['flags']))
        self.assertGreater(len(polls), 3)
        self.assertLess(len(polls), 30)
        # Retaining the screen must never turn cached state into fresh PTT proof.
        with self.assertRaisesRegex(ValueError, '机身状态未同步'):
            head.act('tx-start', 'idle-test', 111., SimpleNamespace(online=True), Ptt(lambda *args: None), [], 'on', False)

    def test_confirmed_off_does_not_turn_unknown_after_thirty_seconds(self):
        _, samples, _ = self.simulate(initially_off=True)
        self.assertTrue(all(s['power'] == 'off' for t, s in samples if t > 45))

    def test_real_blank_display_still_turns_off(self):
        _, samples, _ = self.simulate(blank_at=60)
        self.assertTrue(all(s['power'] == 'on' for t, s in samples if 45 < t < 59))
        self.assertTrue(all(s['power'] == 'off' and not s['dial_ready'] for t, s in samples if t > 61))

    def test_reconnect_requires_new_readback_instead_of_reusing_old_display(self):
        _, samples, _ = self.simulate(disconnect_at=60)
        self.assertTrue(all(s['power'] == 'unknown' and not s['dial_ready'] for t, s in samples if t > 61))
        self.assertTrue(all(s['power_query'] in ('timeout', 'querying') for t, s in samples if t > 75))


if __name__ == '__main__':
    unittest.main()
