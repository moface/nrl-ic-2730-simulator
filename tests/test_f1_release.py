import unittest
from unittest.mock import Mock
from softhead.live_head import WakeHandshake,STARTUP_PANEL
class F1ReleaseTests(unittest.TestCase):
 def setUp(self):self.w=WakeHandshake(10);self.send=Mock()
 def frames(self):return [c.args[1] for c in self.send.call_args_list]
 def reply(self):self.w.observe(self.w.PROBE,10.1,self.send)
 def test_early_display_owes_release_and_cannot_finish_until_tick(self):
  self.reply();self.w.boot_seen=True
  self.assertTrue(self.w.needs_release);self.assertIsNone(self.w.outcome(10.11,True))
  self.w.tick(10.14,self.send);self.assertEqual(self.frames(),[self.w.ANSWER,self.w.RELEASE]);self.assertEqual(self.w.outcome(10.14,True),'on');self.assertIsNone(self.w.pressed_at)
 def test_normal_cold_start_keeps_existing_hold_duration(self):
  self.reply();self.w.tick(10.132,self.send);self.w.boot_seen=True
  self.w.tick(11.30,self.send);self.assertTrue(self.w.needs_release)
  self.w.tick(11.34,self.send);self.assertTrue(self.w.released);self.assertEqual(self.frames().count(STARTUP_PANEL),1)
 def test_disconnect_before_own_init_releases_firmware_press(self):
  self.reply();self.w.close(self.send);self.assertEqual(self.frames(),[self.w.ANSWER,self.w.RELEASE]);self.assertFalse(self.w.needs_release)
 def test_interrupted_before_own_init_releases_immediately(self):
  self.reply();self.w.interrupted=True;self.w.tick(10.11,self.send);self.assertEqual(self.frames(),[self.w.ANSWER,self.w.RELEASE])
 def test_failed_f1_write_still_owes_cleanup(self):
  self.send.side_effect=OSError('test')
  with self.assertRaises(OSError):self.reply()
  self.assertTrue(self.w.needs_release);self.assertTrue(self.w.interrupted)
  self.send.side_effect=None;self.w.tick(10.11,self.send);self.assertTrue(self.w.released)
 def test_failed_own_init_write_is_released(self):
  self.reply();self.send.side_effect=OSError('test')
  with self.assertRaises(OSError):self.w.tick(10.14,self.send)
  self.assertTrue(self.w.needs_release);self.send.side_effect=None;self.w.tick(10.15,self.send);self.assertTrue(self.w.released)
 def test_failed_release_cannot_report_success_and_retries_later(self):
  self.reply();self.w.boot_seen=True;self.send.side_effect=OSError('test')
  with self.assertRaises(OSError):self.w.tick(10.14,self.send)
  self.assertFalse(self.w.released);self.assertIsNone(self.w.outcome(10.15,True))
  self.send.side_effect=None;self.w.tick(10.16,self.send);self.assertFalse(self.w.released)
  self.w.tick(10.22,self.send);self.assertTrue(self.w.released);self.assertEqual(self.w.outcome(10.22,True),'on')
 def test_release_attempts_bounded_and_close_retries_independently(self):
  self.reply();self.w.boot_seen=True;self.send.side_effect=OSError('test')
  for now in [10.14,10.22,10.30,10.38]:
   with self.assertRaises(OSError):self.w.tick(now,self.send)
  count=self.send.call_count;self.w.tick(20,self.send);self.assertEqual(self.send.call_count,count);self.assertTrue(self.w.release_error);self.assertIsNone(self.w.outcome(30,True))
  self.send.side_effect=None;self.w.close(self.send);self.assertFalse(self.w.needs_release)
 def test_no_f1_and_no_press_requires_no_release(self):
  self.w.close(self.send);self.assertEqual(self.frames(),[]);self.assertEqual(self.w.outcome(12,False),'no-handshake')
 def test_display_without_f1_needs_no_cleanup_press(self):
  self.w.boot_seen=True;self.w.tick(10.1,self.send);self.assertEqual(self.frames(),[]);self.assertEqual(self.w.outcome(10.1,True),'on')
 def test_stalled_initialization_does_not_send_late_power_press(self):
  self.reply();self.w.tick(12,self.send);self.assertNotIn(STARTUP_PANEL,self.frames());self.assertTrue(self.w.released)
 def test_timeout_must_release_before_reporting_failure(self):
  self.reply();self.assertIsNone(self.w.outcome(25,False));self.w.tick(25,self.send);self.assertTrue(self.w.released);self.assertEqual(self.w.outcome(25,False),'no-handshake')
 def test_finished_wake_does_not_release_later_session(self):
  self.reply();self.w.boot_seen=True;self.w.tick(10.14,self.send);count=self.send.call_count
  self.w.observe(self.w.PROBE,11,self.send);self.w.tick(20,self.send);self.w.close(self.send);self.assertEqual(self.send.call_count,count)
if __name__=='__main__':unittest.main()
