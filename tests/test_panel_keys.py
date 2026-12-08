import unittest
from unittest.mock import Mock
from collections import deque
from softhead.live_head import PanelKeyState,PanelRelease,LiveHead,Ptt
class PanelKeyTests(unittest.TestCase):
 def setUp(self):self.keys=PanelKeyState();self.send=Mock()
 def press_release(self,offset=15):
  self.keys.begin();p=self.keys.press(offset);self.keys.release(p,1,self.send);return p
 def test_normal_release_is_repeated_once(self):
  self.press_release();self.keys.tick(1.08,self.send);self.keys.tick(10,self.send)
  self.assertEqual([x.args for x in self.send.call_args_list],[(6,bytes.fromhex('fe0f00fd'))]*2);self.assertFalse(self.keys.down)
 def test_same_key_repress_cancels_old_optional_release(self):
  old=self.press_release();self.keys.begin();new=self.keys.press(15);self.keys.tick(2,self.send)
  self.keys.release(old,2,self.send);self.assertEqual(self.send.call_count,1);self.assertEqual(self.keys.down,{15:new.generation})
  self.keys.release(new,2,self.send);self.assertFalse(self.keys.down)
 def test_new_knob_or_power_operation_cancels_optional_copy(self):
  for action,value in [('dial','left-up'),('power','off'),('volume-left',33)]:
   h=LiveHead.__new__(LiveHead);h.panel_keys=PanelKeyState();h.dial_counts=[0,0];h.volume_targets={};h.wake=None
   h.panel_keys.begin();release=h.panel_keys.press(15);send=Mock();h.panel_keys.release(release,0,send)
   ep=Mock(online=True);ptt=Ptt(ep.send);h.act(action,value,.02,ep,ptt,deque(),'on',True)
   h.panel_keys.tick(1,send);self.assertEqual(send.call_count,1,action)
 def test_failed_release_blocks_next_press_until_retry_succeeds(self):
  self.keys.begin();p=self.keys.press(14);self.send.side_effect=[OSError('test'),None,None]
  self.keys.release(p,0,self.send)
  with self.assertRaises(ValueError):self.keys.begin()
  self.keys.tick(.08,self.send);self.assertFalse(self.keys.down);self.keys.begin();self.keys.tick(1,self.send)
  self.assertEqual(self.send.call_count,2)
 def test_failed_release_attempts_are_bounded_and_error_latched(self):
  self.keys.begin();p=self.keys.press(15);self.send.side_effect=OSError('test');self.keys.release(p,0,self.send)
  for t in [.1,.2,.3,.4,1,10]:self.keys.tick(t,self.send)
  self.assertEqual(self.send.call_count,4);self.assertTrue(self.keys.error);self.assertTrue(self.keys.down)
  with self.assertRaisesRegex(ValueError,'直接脱网'):self.keys.begin()
 def test_close_releases_only_owned_group_and_cancels_optional_copy(self):
  self.keys.begin();self.keys.press(14);self.keys.close(self.send)
  self.assertEqual([x.args for x in self.send.call_args_list],[(6,bytes.fromhex('fe0e00fd'))]);self.assertFalse(self.keys.down);self.assertFalse(self.keys.retries)
 def test_close_retries_failed_write_without_new_presses(self):
  self.keys.begin();self.keys.press(15);self.send.side_effect=[OSError('test'),None];self.keys.close(self.send)
  self.assertEqual(self.send.call_count,2);self.assertFalse(self.keys.down)
 def test_failed_press_still_schedules_immediate_release(self):
  h=LiveHead.__new__(LiveHead);ep=Mock(online=True);ep.send_control.side_effect=OSError('test');ptt=Ptt(ep.send);scheduled=deque()
  with self.assertRaises(OSError):h.act('key','mw',10,ep,ptt,scheduled,'on',True)
  due,release=scheduled.popleft();self.assertEqual(due,10);self.assertIsInstance(release,PanelRelease)
  h.panel_keys.release(release,10,ep.send);self.assertFalse(h.panel_keys.down)
 def test_close_flushes_latest_optional_copy_without_replaying_press(self):
  self.press_release();self.keys.close(self.send);self.keys.tick(2,self.send)
  self.assertEqual([x.args for x in self.send.call_args_list],[(6,bytes.fromhex('fe0f00fd'))]*2)
 def test_calibration_keys_are_tracked_and_released_on_stop(self):
  self.keys.send_sync(6,bytes.fromhex('fe0f08fd'),0,self.send);self.assertTrue(self.keys.down)
  self.keys.close(self.send);self.assertEqual(self.send.call_args.args,(6,bytes.fromhex('fe0f00fd')))
 def test_calibration_release_retry_is_cancelled_by_next_step(self):
  self.keys.send_sync(6,bytes.fromhex('fe0f08fd'),0,self.send)
  self.keys.send_sync(6,bytes.fromhex('fe0f00fd'),.2,self.send)
  self.keys.send_sync(6,bytes.fromhex('fe1001fd'),.22,self.send)
  self.keys.tick(1,self.send);self.assertEqual(self.send.call_count,3)
if __name__=='__main__':unittest.main()
