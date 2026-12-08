import unittest
from queue import Queue
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from softhead.live_head import PanelKeyState, ConnectionPowerQuery, LiveHead, Ptt, WakeHandshake, empty_snapshot


class StatusQueryTests(unittest.TestCase):
    def test_bounded_backoff_keeps_last_state_and_accepts_late_full_readback(self):
        q = ConnectionPowerQuery(); sent = []
        send = lambda *args: sent.append(args)
        q.tick(10, send); q.handshake(WakeHandshake.ANSWER, 10.05); q.observe('on', 10.1)
        self.assertEqual(q.confirmed_power, 'on')
        q.tick(25.2, send); q.tick(26.2, send); q.tick(27.2, send); q.tick(28.7, send)
        self.assertEqual(q.phase, 'timeout')
        self.assertEqual(q.confirmed_power, 'on')
        before = len(sent); q.tick(35, send)
        self.assertEqual(len(sent), before)
        q.tick(36.8, send); self.assertEqual(q.phase, 'querying')
        q.observe('off', 25)  # Previous cycle is not proof for this query.
        self.assertEqual(q.phase, 'querying')
        q.observe('off', 37)
        self.assertEqual((q.phase, q.confirmed_power), ('confirmed', 'off'))
        self.assertTrue(all(p == (6, WakeHandshake.PROBE) for p in sent))
        q.reset(); self.assertIsNone(q.confirmed_power)

    def test_page_refreshes_are_coalesced_without_touching_encoder_counts(self):
        head = object.__new__(LiveHead); head.panel_keys = PanelKeyState(); head.wake = head.dial_sync = None
        head.dial_counts = [17, 39]
        endpoint = Mock(online=True); ptt = Ptt(endpoint.send)
        from collections import deque
        for now in (10, 10.1, 10.2):
            head.act('display-poll', 'status', now, endpoint, ptt, deque(), 'off', True)
        endpoint.send.assert_called_once_with(6, WakeHandshake.PROBE)
        self.assertEqual(head.dial_counts, [17, 39])


class StatusRecoveryLoopTests(unittest.TestCase):
    def test_quiet_offline_reconnect_and_incomplete_patch_never_fake_confirmation(self):
        head = object.__new__(LiveHead); head.panel_keys = PanelKeyState()
        head.stop_event, head.requests, head.audio = Event(), Queue(), Mock()
        head.volume_targets, head.sql_targets = {}, {}
        head.dial_counts, head.dial_sync, head.dial_sync_result = [17, 39], None, None
        head.wake = head.wake_result = head.last_power_off = None
        head.last_power_off_revision = head.power_readback_revision = 0
        head.recorder, head.allow_tx, head.snapshot = None, False, empty_snapshot()
        on = bytes.fromhex('fe0000000434333834354f4f3030323ff4424034333833314f4f3030380000024000fd')
        cells = [0] * 32; cells[3:13] = cells[17:27] = b' ' * 10
        off = bytes([254, 0, *cells, 253])
        packets, sent, snapshots = [], [], []

        class Endpoint:
            now = 10.
            after_reconnect = False

            @property
            def online(self): return not 45 <= self.now < 52

            def heartbeat(self, status): pass

            def send(self, kind, payload, *args):
                sent.append((self.now, payload))
                if payload != WakeHandshake.PROBE: return
                if not self.online or 20 <= self.now < 35: return
                frame = off if 35 <= self.now < 45 else on
                if self.now >= 52 and not self.after_reconnect:
                    self.after_reconnect = True
                    frame = bytes.fromhex('fe0d03fd')  # Old LCD must not be reused.
                packets.append((self.now + .02, WakeHandshake.ANSWER))
                packets.append((self.now + .1, frame))

            def receive(self):
                snapshots.append((self.now, dict(head.snapshot)))
                self.now += .05
                if self.now >= 70: head.stop_event.set()
                if packets and packets[0][0] <= self.now:
                    _, frame = packets.pop(0)
                    return SimpleNamespace(kind=6, payload=frame)
                return None

        endpoint = Endpoint()
        with patch('softhead.live_head.monotonic', side_effect=lambda: endpoint.now):
            head.loop(endpoint, Ptt(endpoint.send))
        def at(now): return next(s for t, s in snapshots if t >= now)
        self.assertEqual(at(12)['power'], 'on')
        self.assertTrue(at(12)['power_confirmed'])
        self.assertTrue(at(12)['dial_ready'])
        self.assertEqual(at(30)['power'], 'on')  # Last display stays visible.
        self.assertFalse(at(30)['power_confirmed'])
        self.assertEqual(at(30)['power_query'], 'timeout')
        self.assertEqual(at(38)['power'], 'off')  # Body recovers independently.
        self.assertTrue(at(38)['power_confirmed'])
        self.assertEqual(at(48)['power'], 'unknown')  # NRL link really dropped.
        self.assertEqual(at(52.5)['power'], 'unknown')  # A meter patch is not a full LCD.
        self.assertEqual(at(55)['power'], 'on')
        self.assertTrue(at(55)['power_confirmed'])
        self.assertTrue(at(55)['dial_ready'])  # Fresh F1 + full LCD establishes the reset baseline.
        self.assertTrue(all(p in (WakeHandshake.PROBE, WakeHandshake.POLL) for _, p in sent))
        self.assertFalse(any(45 <= t < 52 for t, _ in sent))


if __name__ == '__main__': unittest.main()
