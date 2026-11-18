import unittest
from unittest.mock import Mock, patch

from softhead.server import LiveSession, POWER_OFF_REQUIRED


class HostOfflineTests(unittest.TestCase):
    def setUp(self):
        self.session = LiveSession(('localhost', 60050), False, Mock(callsign='N0CALL'),
                                   0, 60, 300)
        self.head = self.session.head = Mock()
        self.head.close.return_value = True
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
        with patch.object(self.session, 'lookup_host_online', return_value=True):
            self.assertEqual(self.session.disconnect_after_power_off(shutdown=False), POWER_OFF_REQUIRED)
        self.head.request.assert_not_called()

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
