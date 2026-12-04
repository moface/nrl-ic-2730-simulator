from hashlib import sha256
from threading import Event, Lock
from types import SimpleNamespace
from unittest.mock import Mock
import unittest
from softhead.live_head import Ptt, AudioListeners
from softhead.server import PreviewHandler


class TransmitTapTests(unittest.TestCase):
    def test_only_frames_actually_sent_are_published_exactly_once(self):
        sent=[];published=[]
        ptt=Ptt(lambda *args:sent.append(args),on_audio=published.append)
        ptt.start('a'*32,10)
        frames=[bytes([i])*100 for i in range(3)]
        ptt.feed('a'*32,frames,10.01)
        self.assertEqual(published,[])  # Upload acceptance is not UDP transmission.
        for now in [10.02,10.04,10.06]:ptt.tick(now)
        audio=[args[1] for args in sent if args[0]==1]
        self.assertEqual(audio,frames)
        self.assertEqual(published,[(sha256(('a'*32).encode()).hexdigest(),f) for f in frames])
    def test_send_failure_and_discarded_backlog_are_not_monitored(self):
        published=[]
        def send(kind,*args):
            if kind==1:raise OSError('UDP failed')
        ptt=Ptt(send,on_audio=published.append);ptt.start('a'*32,10);ptt.feed('a'*32,[bytes(100)],10.01)
        with self.assertRaises(OSError):ptt.tick(10.02)
        self.assertEqual(published,[])
    def test_release_drops_unsent_frames_without_playing_them(self):
        published=[];ptt=Ptt(Mock(),on_audio=published.append);ptt.start('a'*32,10)
        ptt.feed('a'*32,[bytes(100)]*3,10.01);ptt.stop('a'*32,10.02)
        ptt.tick(10.2);self.assertEqual(published,[])
    def test_slow_listener_does_not_block_sender(self):
        listeners=AudioListeners();queue=listeners.subscribe()
        for i in range(100):listeners.publish(('session',bytes([i])*100))
        self.assertEqual(queue.qsize(),24)
        self.assertEqual(queue.get()[1],bytes([76])*100)
        listeners.unsubscribe(queue)


class MonitorEndpointTests(unittest.TestCase):
    def handler(self, owner, frames):
        from io import BytesIO
        h=object.__new__(PreviewHandler);h.path='/softhead/debug/tx-monitor?owner=page'
        h.headers={'Cookie':'cookie','X-Softhead-Audio':'1'};h.command='GET'
        h.connection=Mock();h.wfile=BytesIO();h.send_response=Mock();h.send_header=Mock();h.end_headers=Mock();h.send_error=Mock()
        h.session_alive=lambda:True
        h.socket_context=lambda:__import__('contextlib').nullcontext()
        stop=Event()
        class Frames:
            def get(self,timeout):
                frame=frames.pop(0)
                if not frames:stop.set()
                return frame
        queue=Frames();listeners=Mock();listeners.subscribe.return_value=queue
        head=SimpleNamespace(stop_event=stop,tx_audio=listeners)
        h.server=SimpleNamespace(socket_sessions={'page':owner},live=SimpleNamespace(active=head))
        return h,listeners
    def test_other_pages_receive_encoded_sent_audio_but_own_frames_are_suppressed(self):
        owner=SimpleNamespace(identity=('softhead_session','cookie'),closed=False,lock=Lock(),transmissions=['own'])
        frame=bytes(range(100));h,listeners=self.handler(owner,[('own',frame),('other',frame)])
        h.transmit_monitor();self.assertEqual(h.wfile.getvalue(),b'\x00\x01'+frame)
        listeners.unsubscribe.assert_called_once()
    def test_cookie_or_operator_scope_cannot_attach_to_other_page(self):
        owner=SimpleNamespace(identity=('softhead_operator_session','cookie'),closed=False)
        h,listeners=self.handler(owner,[]);h.transmit_monitor()
        h.send_error.assert_called_once_with(403);listeners.subscribe.assert_not_called()
