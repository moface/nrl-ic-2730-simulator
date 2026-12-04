from datetime import datetime,timezone,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock,patch
import unittest
from collections import deque
from softhead.live_head import LiveHead,Ptt
from softhead.recording import Recorder,transmit_frequencies

class RoutingTests(unittest.TestCase):
    def test_main_band_precision_and_unreadable_screen(self):
        state={'flags':[['MAIN'],[]],'lcd':['1451O62   ','43831OO   ']}
        self.assertEqual(transmit_frequencies(state),('145.10625',))
        state['flags']=[[],['MAIN']];self.assertEqual(transmit_frequencies(state),('438.310',))
        state['lcd'][1]='MUTE      ';self.assertEqual(transmit_frequencies(state),())
        state['flags']=[['MAIN'],['MAIN']];self.assertEqual(transmit_frequencies(state),())
        self.assertEqual(transmit_frequencies({}),())
    def test_latched_route_and_single_tap_independent_of_monitor_subscribers(self):
        head=object.__new__(LiveHead);head.allow_tx=True;head.recorder=Mock(enabled=True)
        head.tx_audio=Mock();head.snapshot={'flags':[['MAIN'],[]],'lcd':['1451O62   ','43831OO   ']}
        head.tx_recording_frequencies=()
        endpoint=Mock(online=True);ptt=Ptt(endpoint.send,on_audio=head.sent_audio)
        head.act('tx-start','a'*32,10,endpoint,ptt,deque(),'on',True)
        head.snapshot={'flags':[[],['MAIN']],'lcd':['MUTE      ','43831OO   ']}
        frame=bytes(range(100));ptt.feed('a'*32,[frame],10.01);head.recorder.submit_tx.assert_not_called()
        ptt.tick(10.02)
        head.recorder.submit_tx.assert_called_once_with(('145.10625',),frame)
        self.assertEqual(head.tx_audio.publish.call_count,1)
        head.recorder.enabled=False;ptt.feed('a'*32,[frame],10.04);ptt.tick(10.06)
        self.assertEqual(head.recorder.submit_tx.call_count,1)

class Encoder:
    def encode(self,frame,*,transmit=False):return (b'T' if transmit else b'R')+frame
    def finish(self):return b'!'

class RecordingWorkerTests(unittest.TestCase):
    def run_queue(self,events):
        folder=TemporaryDirectory();self.addCleanup(folder.cleanup)
        recorder=Recorder(folder.name);recorder.enabled=True
        for stamp,date,routes,frame,source in events:recorder.queue.put((stamp,date,routes,frame,source))
        recorder.halt.set()
        with patch('softhead.recording.Mp3Encoder',Encoder):recorder.run()
        return recorder,Path(folder.name)
    def test_short_transmit_is_not_cut_by_receive_stabilisation_or_stop(self):
        date=datetime(2026,12,4,0,10,tzinfo=timezone(timedelta(hours=8)))
        rec,folder=self.run_queue([(1,date,('145.500',),b'first','tx'),(1.0125,date,('145.500',),b'last','tx')])
        self.assertEqual((folder/'2026-12-04_00_145.500.mp3').read_bytes(),b'TfirstTlast!')
        self.assertEqual(rec.dropped,0)
    def test_rx_tx_share_hour_file_and_next_hour_uses_new_file(self):
        date=datetime(2026,12,4,0,59,59,tzinfo=timezone(timedelta(hours=8)))
        events=[(0,date,('145.500',),None,'rx'),(.4,date,('145.500',),b'rx','rx'),(.8,date,('145.500',),b'tx','tx'),(.9,date+timedelta(seconds=2),('145.500',),b'next','tx')]
        _,folder=self.run_queue(events)
        self.assertEqual((folder/'2026-12-04_00_145.500.mp3').read_bytes(),b'RrxTtx!')
        self.assertEqual((folder/'2026-12-04_01_145.500.mp3').read_bytes(),b'Tnext!')
    def test_unknown_tx_frequency_logged_without_filing_under_rx_side(self):
        date=datetime.now().astimezone();rec,folder=self.run_queue([(1,date,(),b'unknown','tx')])
        self.assertFalse(list(folder.glob('*.mp3')));self.assertEqual(rec.dropped,1)
        self.assertIn('no_tx_main_frequency',(folder/'unassigned.jsonl').read_text())
    def test_recording_lock_contention_never_blocks_ptt_worker(self):
        with TemporaryDirectory() as folder:
            recorder=Recorder(folder);recorder.enabled=True
            with recorder.lock:recorder.submit_tx(('145.500',),bytes(100))
            self.assertTrue(recorder.queue.empty())
            self.assertEqual(recorder.status()['skipped_frames'],1)


class EncoderGainTests(unittest.TestCase):
    def test_tx_uses_original_alaw_level_and_rx_keeps_existing_boost(self):
        from ctypes import c_ubyte
        from softhead.recording import Mp3Encoder,RECORDING_PCM
        from softhead.denoise import ALAW
        encoder=object.__new__(Mp3Encoder);encoder.lib=Mock();encoder.state=1;encoder.output=(c_ubyte*8192)()
        levels=[]
        def encode(state,left,right,count,output,size):levels.append([left[i] for i in range(count)]);return 0
        encoder.lib.lame_encode_buffer.side_effect=encode
        frame=bytes([0x85,0x05,0xd5]);encoder.encode(frame);encoder.encode(frame,transmit=True)
        self.assertEqual(levels[0],[RECORDING_PCM[b] for b in frame]);self.assertEqual(levels[1],[ALAW[b] for b in frame])

class NativeMp3Tests(unittest.TestCase):
    @unittest.skipUnless(__import__('ctypes.util',fromlist=['find_library']).find_library('mp3lame'),'native LAME not installed')
    def test_synthetic_transmit_writes_real_mp3_without_touching_existing_recordings(self):
        with TemporaryDirectory() as folder:
            r=Recorder(folder);r.enabled=True;r.submit_tx(('145.500',),bytes([0x85])*100);r.halt.set();r.run()
            files=list(Path(folder).glob('*.mp3'));self.assertEqual(len(files),1)
            self.assertGreater(files[0].stat().st_size,100)
            self.assertEqual(files[0].read_bytes()[0],0xff)
            self.assertIsNone(r.error)
