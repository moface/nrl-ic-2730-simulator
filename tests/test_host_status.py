import unittest
from unittest.mock import Mock, patch

from softhead.server import LiveSession, POWER_OFF_REQUIRED


class HostOfflineTests(unittest.TestCase):
    def test_offline_status_overrides_cached_on_without_mutating_head(self):
        self.head.snapshot.update(power='on', host_fresh=False, readback_stale=True)
        with patch.object(self.session, 'host_online_hint', return_value=False):
            self.assertEqual(self.session.snapshot['power'], 'unknown')
        self.assertEqual(self.head.snapshot['power'], 'on')
        for online in (True, None):
            with patch.object(self.session, 'host_online_hint', return_value=online):
                self.assertEqual(self.session.snapshot['power'], 'on')

    def setUp(self):
        self.session = LiveSession(('localhost', 60050), False, Mock(callsign='N0CALL'),
                                   0, 60, 300)
        self.head = self.session.head = Mock()
        self.head.close.return_value = True
        self.head.request.return_value = None
        self.head.stop_event.is_set.return_value = False
        self.head.snapshot = dict(online=True, power='unknown', busy=False, tx=False,
                                  tx_releasing=False, flags=[[], []])

    def test_confirmed_offline_disconnects_without_power_toggle(self):
        with patch.object(self.session, 'lookup_host_online', return_value=False):
            self.assertIsNone(self.session.disconnect_after_power_off(shutdown=False))
        self.head.close.assert_called_once()
        self.head.request.assert_not_called()

    def test_uncertain_nrl_status_does_not_disconnect_unknown_power(self):
        for result in (True, None):
            with patch.object(self.session, 'lookup_host_online', return_value=result):
                self.assertIn('未同步', self.session.disconnect_after_power_off(shutdown=False))
        self.head.close.assert_not_called()

    def test_online_powered_on_still_requires_confirmation(self):
        self.head.snapshot['power'] = 'on'
        self.head.request.side_effect = lambda action, value: self.head.snapshot.update(power_readback_revision=1)
        with patch.object(self.session, 'lookup_host_online', return_value=True):
            self.assertEqual(self.session.disconnect_after_power_off(shutdown=False), POWER_OFF_REQUIRED)
        self.head.request.assert_called_once_with('display-poll', 'power')

    def test_already_off_never_sends_a_power_key_even_with_shutdown_selected(self):
        for shutdown in (False, True):
            self.session.head = self.head
            self.head.reset_mock()
            self.head.snapshot.update(power='off', online=False)
            self.assertIsNone(self.session.disconnect_after_power_off(shutdown))
            self.head.request.assert_not_called()
            self.head.close.assert_called_once()

    def test_stale_on_snapshot_refreshes_to_off_without_power_key(self):
        self.head.snapshot['power'] = 'on'
        self.head.request.side_effect = lambda action, value: self.head.snapshot.update(power='off')
        with patch.object(self.session, 'lookup_host_online', return_value=True):
            self.assertIsNone(self.session.disconnect_after_power_off(shutdown=True))
        self.head.request.assert_called_once_with('display-poll', 'power')
        self.head.close.assert_called_once()

    def test_unknown_after_reconnect_can_confirm_off_by_read_only_poll(self):
        self.head.request.side_effect = lambda action, value: self.head.snapshot.update(power='off')
        with patch.object(self.session, 'lookup_host_online', return_value=True):
            self.assertIsNone(self.session.disconnect_after_power_off(shutdown=False))
        self.head.request.assert_called_once_with('display-poll', 'power')
        self.head.close.assert_called_once()

    def test_confirmed_on_sends_only_one_shutdown_then_waits_for_off(self):
        self.head.snapshot['power'] = 'on'
        def request(action, value):
            if action == 'display-poll': self.head.snapshot['power_readback_revision'] = 1
            elif action == 'power-off-safe': self.head.snapshot['power'] = 'off'
        self.head.request.side_effect = request
        with patch.object(self.session, 'lookup_host_online', return_value=True):
            self.assertIsNone(self.session.disconnect_after_power_off(shutdown=True))
        self.assertEqual([call.args for call in self.head.request.call_args_list],
                         [('display-poll', 'power'), ('power-off-safe', 'off')])
        self.head.close.assert_called_once()

    def test_recent_shutdown_without_confirmed_result_is_not_repeated(self):
        self.head.snapshot.update(power='on', power_off_requested=True)
        self.head.request.side_effect = lambda action, value: self.head.snapshot.update(power_readback_revision=1)
        with patch.object(self.session, 'lookup_host_online', return_value=True):
            self.assertIn('未重复', self.session.disconnect_after_power_off(shutdown=True))
        self.head.request.assert_called_once_with('display-poll', 'power')
        self.head.close.assert_not_called()

    def test_live_incremental_readbacks_can_confirm_on_without_full_snapshot(self):
        self.head.snapshot.update(power='on', host_fresh=True, power_off_requested=False)
        clock = [10.]
        def sleep(seconds): clock[0] += seconds
        with patch.object(self.session, 'lookup_host_online', return_value=True), \
             patch('softhead.server.monotonic', side_effect=lambda: clock[0]), \
             patch('softhead.server.sleep', side_effect=sleep):
            self.assertEqual(self.session.disconnect_after_power_off(shutdown=False), POWER_OFF_REQUIRED)
        self.head.request.assert_called_once_with('display-poll', 'power')
        self.head.close.assert_not_called()

    def test_no_fresh_power_readback_never_sends_shutdown(self):
        self.head.snapshot['power'] = 'on'
        clock = [10.]
        def sleep(seconds): clock[0] += seconds
        with patch.object(self.session, 'lookup_host_online', return_value=True), \
             patch('softhead.server.monotonic', side_effect=lambda: clock[0]), \
             patch('softhead.server.sleep', side_effect=sleep):
            self.assertIn('未发送电源', self.session.disconnect_after_power_off(shutdown=True))
        self.head.request.assert_called_once_with('display-poll', 'power')
        self.head.close.assert_not_called()

    def test_offline_idle_counts_from_last_activity(self):
        self.head.snapshot.update(host_fresh=False, lcd=['old', 'display'])
        with patch.object(self.session, 'host_online_hint', return_value=False), patch('softhead.server.monotonic') as clock:
            self.session.last_activity = 0
            clock.return_value = 100
            self.session.expire_idle()
            self.session.last_activity = 150
            clock.return_value = 449
            self.session.expire_idle()
            self.head.close.assert_not_called()
            clock.return_value = 450
            self.session.expire_idle()
        self.assertEqual(self.session.offline_reason, 'host-offline-idle')

    def test_unknown_or_online_nrl_status_resets_offline_timer(self):
        self.head.snapshot.update(host_fresh=False, lcd=[' ' * 10] * 2)
        for status in (True, None):
            with patch.object(self.session, 'host_online_hint', side_effect=[False, status]), patch('softhead.server.monotonic', return_value=100):
                self.session.expire_idle()
                self.assertEqual(self.session.off_since, 100)
                self.session.expire_idle()
                self.assertIsNone(self.session.off_since)
        self.head.close.assert_not_called()
