"""F0 resets both radio encoders; accept zero only after its F1 and full LCD."""
import unittest
from softhead.live_head import ConnectionPowerQuery, WakeHandshake


class DialHandshakeTests(unittest.TestCase):
    def test_ack_and_post_ack_full_display_are_both_required_and_consumed_once(self):
        q = ConnectionPowerQuery(); q.sent(10)
        q.observe('on', 10.05)
        self.assertFalse(q.take_dial_baseline())
        q.handshake(WakeHandshake.PROBE, 10.06)
        q.observe('on', 10.07)
        self.assertFalse(q.take_dial_baseline())
        q.handshake(WakeHandshake.ANSWER, 10.1)
        q.observe('on', 10.07)
        self.assertFalse(q.take_dial_baseline())
        q.observe('on', 10.2)
        self.assertTrue(q.take_dial_baseline())
        self.assertFalse(q.take_dial_baseline())
        q.observe('on', 10.2)
        self.assertFalse(q.take_dial_baseline())

    def test_retry_discards_previous_handshake_and_missing_ack_never_enables_dial(self):
        q = ConnectionPowerQuery(); sent = []
        q.sent(10); q.handshake(WakeHandshake.ANSWER, 10.1)
        q.tick(11.1, lambda *args: sent.append(args))
        q.observe('on', 11.2)
        self.assertFalse(q.take_dial_baseline())
        q.tick(12.2, lambda *args: sent.append(args)); q.observe('on', 12.3)
        q.tick(13.5, lambda *args: sent.append(args))
        self.assertFalse(q.dial_pending)
        self.assertFalse(q.take_dial_baseline())
        self.assertEqual(sent, [(6, WakeHandshake.PROBE)] * 2)
        self.assertEqual(q.confirmed_power, 'on')

    def test_off_and_reset_do_not_leave_a_ready_baseline(self):
        q = ConnectionPowerQuery(); q.sent(10)
        q.handshake(WakeHandshake.ANSWER, 10.1); q.observe('off', 10.2)
        self.assertFalse(q.take_dial_baseline())
        q.sent(20); q.handshake(WakeHandshake.ANSWER, 20.1); q.observe('on', 20.2)
        q.reset()
        self.assertFalse(q.take_dial_baseline())


    def test_another_heads_handshake_invalidates_the_previous_epoch(self):
        q = ConnectionPowerQuery(); q.sent(10)
        q.handshake(WakeHandshake.ANSWER, 10.1); q.observe('on', 10.2)
        self.assertTrue(q.take_dial_baseline())
        self.assertTrue(q.handshake(WakeHandshake.ANSWER, 12))
        q.observe('on', 10.2)
        self.assertFalse(q.take_dial_baseline())
        q.observe('on', 12.1)
        self.assertTrue(q.take_dial_baseline())
