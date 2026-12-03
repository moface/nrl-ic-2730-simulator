import socket
import threading
import time
import unittest
from collections import deque
from unittest.mock import Mock

from softhead.live_head import LiveHead, Ptt, WakeHandshake
from softhead.nrl_endpoint import Identity
from softhead.protocol import decode_packet


class ManualDisplaySyncTests(unittest.TestCase):
    def test_manual_sync_sends_f0_without_initialization_or_power_key(self):
        head = object.__new__(LiveHead)
        head.wake = head.dial_sync = None
        endpoint = Mock(online=True)
        scheduled = deque()
        head.act('display-poll', 'on-sync', 10, endpoint, Ptt(endpoint.send), scheduled, 'unknown', False)
        endpoint.send.assert_called_once_with(6, WakeHandshake.PROBE)
        self.assertIsNone(head.wake)
        self.assertEqual(list(scheduled), [])

    def test_busy_radio_rejects_sync(self):
        for mode in ('key', 'tx', 'release', 'wake', 'dial-sync'):
            with self.subTest(mode=mode):
                head = object.__new__(LiveHead); head.wake = head.dial_sync = None
                endpoint = Mock(online=True); ptt = Ptt(endpoint.send); scheduled = deque()
                if mode == 'key': scheduled.append((11, b'key'))
                if mode == 'tx': ptt.owner = 'test'
                if mode == 'release': ptt.releases.append(11)
                if mode == 'wake': head.wake = Mock()
                if mode == 'dial-sync': head.dial_sync = Mock()
                with self.assertRaises(ValueError):
                    head.act('display-poll', 'on-sync', 10, endpoint, ptt, scheduled, 'on', True)
                endpoint.send.assert_not_called()

    def test_safe_power_confirmation_uses_f0(self):
        head = object.__new__(LiveHead); head.wake = head.dial_sync = None
        endpoint = Mock(online=True)
        head.act('display-poll', 'power', 10, endpoint, Ptt(endpoint.send), deque(), 'unknown', False)
        endpoint.send.assert_called_once_with(6, WakeHandshake.PROBE)

    def test_udp_reconnect_timeout_then_explicit_sync_accepts_new_display(self):
        panel, host = Identity('N0CALL', 3), Identity('N0CALL', 0)
        sent, errors = [], []
        stop = threading.Event(); respond = threading.Event()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as radio:
            radio.bind(('127.0.0.1', 0)); radio.settimeout(.05)
            def serve():
                while not stop.is_set():
                    try: raw, address = radio.recvfrom(2048)
                    except socket.timeout: continue
                    except OSError: return
                    try:
                        packet = decode_packet(raw)
                        if packet.kind == 2: radio.sendto(panel.packet(3), address)
                        elif packet.kind == 6:
                            sent.append(packet.payload)
                            if packet.payload == WakeHandshake.PROBE and respond.is_set():
                                lcd = bytes.fromhex('fe0000000434333834354f4f3030323ff4424034333833314f4f3030380000024000fd')
                                radio.sendto(host.packet(6, lcd), address)
                    except Exception as e: errors.append(str(e)); return
            worker = threading.Thread(target=serve, daemon=True); worker.start()
            live = LiveHead(radio.getsockname(), identity=panel, host_ssid=0)
            def until(predicate, seconds=5):
                deadline = time.monotonic() + seconds
                while time.monotonic() < deadline:
                    if predicate(): return
                    time.sleep(.005)
                self.fail(str(live.snapshot))
            try:
                until(lambda: live.snapshot['power_query'] == 'timeout')
                self.assertEqual(live.snapshot['power'], 'unknown')
                self.assertEqual(sent.count(WakeHandshake.PROBE), 3)
                respond.set()
                self.assertIsNone(live.request('display-poll', 'on-sync'))
                until(lambda: live.snapshot['power'] == 'on', 1)
                self.assertEqual(live.snapshot['power_query'], 'confirmed')
                self.assertEqual(sent.count(WakeHandshake.PROBE), 4)
                self.assertTrue(all(p in (WakeHandshake.POLL, WakeHandshake.PROBE) for p in sent))
                self.assertFalse(live.snapshot['dial_ready'])
                self.assertEqual(errors, [])
            finally:
                live.close(); stop.set(); worker.join(timeout=1)


if __name__ == '__main__': unittest.main()
