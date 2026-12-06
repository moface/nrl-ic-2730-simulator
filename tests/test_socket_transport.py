"""Exercise real authenticated upgrades, isolation and binary PTT with a fake radio."""
import http.client
from contextlib import redirect_stdout
import json
import select
import socket
from pathlib import Path
from functools import partial
from threading import Thread
import time
import unittest
from unittest.mock import Mock
from urllib.parse import urlencode
from wsproto import WSConnection, ConnectionType
from wsproto.events import Request, TextMessage, BytesMessage, CloseConnection, Ping, AcceptConnection
from softhead.config import setup
from softhead.live_head import empty_snapshot
from softhead.server import DIST, PreviewHandler, PreviewServer


class Client:
    def __init__(self, port, path, cookie, origin='https://radio.example.org'):
        self.sock=socket.create_connection(('127.0.0.1',port),timeout=2)
        self.ws=WSConnection(ConnectionType.CLIENT)
        headers=[(b'cookie',cookie.encode()),(b'origin',origin.encode())]
        self.sock.sendall(self.ws.send(Request(host='radio.example.org',target=path,extra_headers=headers)))
        self.queue=[]
        self.accepted=False
    def messages(self, timeout=.15):
        end=time.monotonic()+timeout
        result=[]
        while time.monotonic()<end:
            if not select.select([self.sock],[],[],max(0,end-time.monotonic()))[0]:break
            data=self.sock.recv(65536)
            if not data:break
            self.ws.receive_data(data)
            for event in self.ws.events():
                if isinstance(event,AcceptConnection):self.accepted=True
                elif isinstance(event,TextMessage):result.append(json.loads(event.data))
                elif isinstance(event,Ping):self.sock.sendall(self.ws.send(event.response()))
        return result
    def send(self, value):self.sock.sendall(self.ws.send(TextMessage(data=json.dumps(value))))
    def binary(self,value):self.sock.sendall(self.ws.send(BytesMessage(data=value)))
    def close(self):
        try:self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:pass
        self.sock.close()


class SocketTests(unittest.TestCase):
    def setUp(self):
        s=self.server=PreviewServer(('127.0.0.1',0),partial(PreviewHandler,directory=str(DIST)))
        s.public_origin='https://radio.example.org';s.trusted_proxies=setup({'web':{'trusted_proxies':['127.0.0.1']}},Path('.'))[5]
        s.authorization=b'test-password';s.operator_authorization=b'operator';s.username='admin';s.web_files={p.name for p in DIST.iterdir() if p.is_file()}
        s.live=Mock(snapshot={**empty_snapshot(True),'online':True,'network_enabled':True,'power':'on'})
        s.live.request.return_value=None
        self.thread=Thread(target=s.serve_forever,daemon=True);self.thread.start()
        self.clients=[]
    def tearDown(self):
        for c in self.clients:c.close()
        self.server.shutdown();self.server.server_close();self.thread.join()
    def login(self, operator=False):
        c=http.client.HTTPConnection('127.0.0.1',self.server.server_port)
        path='/softhead/operator.html' if operator else '/softhead/?mode=live'
        pw='operator' if operator else 'test-password'
        c.request('POST',path,urlencode({'password':pw}),{'Host':'radio.example.org','Origin':'https://radio.example.org','Content-Type':'application/x-www-form-urlencoded'})
        r=c.getresponse();self.assertEqual(r.status,303);cookie=r.headers['Set-Cookie'].split(';',1)[0];r.read();c.close();return cookie
    def connect(self, path='/softhead/debug/live/socket', cookie=None):
        c=Client(self.server.server_port,path,cookie or self.login());self.clients.append(c);return c
    def pair(self, operator=False):
        cookie=self.login(operator);base='/softhead/operator/live/socket' if operator else '/softhead/debug/live/socket'
        c=self.connect(base,cookie);messages=c.messages();self.assertTrue(c.accepted)
        owner=next(m['connection'] for m in messages if m['type']=='ready')
        a=self.connect(base+'?channel=audio&owner='+owner,cookie);self.assertTrue(any(m['type']=='ready' for m in a.messages()))
        return c,a
    def test_legacy_console_can_log_chinese_without_closing_control(self):
        output = bytearray()
        class Console:
            def write(self, text):
                output.extend(text.encode('cp1252'))
                return len(text)
            def flush(self):
                pass
        with redirect_stdout(Console()):
            c = self.connect()
            c.messages()
            c.send({'id': 901, 'diagnostic': {'event': 'stage', 'phase': '正在准备麦克风'}})
            c.messages()
            c.send({'id': 902, 'probe': True})
            self.assertTrue(any(m['type'] == 'probe' for m in c.messages()))
        rows = [json.loads(line) for line in output.decode('ascii').splitlines()]
        self.assertTrue(any(row.get('details', {}).get('phase') == '正在准备麦克风' for row in rows))
        self.server.live.request.assert_not_called()

    def test_failed_log_output_does_not_close_control(self):
        class Console:
            def write(self, text):
                raise OSError('log pipe unavailable')
            def flush(self):
                pass
        with redirect_stdout(Console()):
            c = self.connect()
            c.messages()
            c.send({'id': 901, 'diagnostic': {'event': 'stage', 'phase': '准备麦克风'}})
            c.messages()
            c.send({'id': 902, 'probe': True})
            self.assertTrue(any(m['type'] == 'probe' for m in c.messages()))
        self.server.live.request.assert_not_called()

    def test_network_probe_is_readonly_rate_limited_and_does_not_touch_radio(self):
        c = self.connect()
        c.messages()
        c.send({'id': 901, 'probe': True, 'action': 'tx-start', 'value': 'unused'})
        response = next(m for m in c.messages() if m['type'] == 'probe')
        self.assertEqual(response['id'], 901)
        self.assertGreater(response['server_time'], 0)
        c.send({'id': 902, 'probe': True})
        self.assertFalse(any(m['type'] == 'probe' for m in c.messages()))
        self.server.live.request.assert_not_called()

    def test_state_push_on_change_and_no_idle_repeated_snapshot(self):
        c=self.connect();messages=c.messages();self.assertEqual(sum(m['type']=='state' for m in messages),1)
        self.assertEqual(c.messages(),[])
        self.server.live.snapshot={**self.server.live.snapshot,'lcd':['145500O   ','438500O   ']}
        self.assertEqual(next(m['state']['lcd'][0] for m in c.messages() if m['type']=='state'),'145500O   ')
        self.server.live.request.assert_not_called()
    def test_binary_audio_and_control_disconnect_release_only_own_token(self):
        c,a=self.pair();token='ab'*16
        c.send({'id':1,'action':'tx-start','value':token});self.assertEqual(next(m['status'] for m in c.messages() if m['type']=='reply'),200)
        frame=bytes(range(100));a.binary(bytes.fromhex(token)+frame*4);a.messages(.05)
        self.server.live.request.assert_any_call('tx-audio',(token,[frame]*4))
        c.close();self.clients.remove(c);time.sleep(.1)
        self.server.live.request.assert_any_call('tx-stop',token)
    def test_audio_disconnect_releases_and_old_token_cannot_feed_new_session(self):
        c,a=self.pair();token='12'*16
        c.send({'id':1,'action':'tx-start','value':token});c.messages()
        a.close();self.clients.remove(a);time.sleep(.1)
        self.server.live.request.assert_any_call('tx-stop',token)
    def test_operator_cannot_power_or_change_frequency_through_socket(self):
        c,a=self.pair(True)
        for id,action in enumerate(['power','dial','network'],1):
            c.send({'id':id,'action':action,'value':'off'})
            self.assertEqual(next(m['status'] for m in c.messages() if m['type']=='reply'),403)
        self.server.live.request.assert_not_called()
    def test_start_without_audio_and_forged_audio_owner_rejected(self):
        c=self.connect();messages=c.messages();owner=next(m['connection'] for m in messages if m['type']=='ready')
        c.send({'id':1,'action':'tx-start','value':'ab'*16})
        self.assertEqual(next(m['status'] for m in c.messages() if m['type']=='reply'),409)
        other=self.connect('/softhead/debug/live/socket?channel=audio&owner='+owner,cookie=self.login())
        self.assertFalse(other.accepted);other.messages();self.assertFalse(other.accepted)
        self.server.live.request.assert_not_called()
    def test_unowned_binary_cannot_inject_audio(self):
        c,a=self.pair();a.binary(bytes.fromhex('ff'*16)+bytes(100));a.messages()
        self.server.live.request.assert_not_called()
    def test_cross_origin_upgrade_is_forbidden(self):
        c=Client(self.server.server_port,'/softhead/debug/live/socket',self.login(),origin='https://evil.example')
        self.clients.append(c);c.messages();self.assertFalse(c.accepted);self.server.live.request.assert_not_called()
    def test_fragmented_control_and_oversize_close_release(self):
        c,a=self.pair();token='cd'*16
        c.sock.sendall(c.ws.send(TextMessage(data='{"id":1,"action":"tx-',message_finished=False)))
        c.sock.sendall(c.ws.send(TextMessage(data='start","value":"'+token+'"}')))
        self.assertEqual(next(m['status'] for m in c.messages() if m['type']=='reply'),200)
        c.sock.sendall(c.ws.send(TextMessage(data=' '*5000)))
        c.messages(.1);self.server.live.request.assert_any_call('tx-stop',token)

    def test_real_ptt_token_ownership_survives_other_page_disconnect_and_fast_repress(self):
        from collections import deque
        from softhead.live_head import LiveHead, Ptt
        head=object.__new__(LiveHead);head.allow_tx=True
        endpoint=Mock(online=True);ptt=Ptt(endpoint.send);now=[10.0]
        def operate(action,value):
            try:head.act(action,value,now[0],endpoint,ptt,deque(),'on',True)
            except ValueError as error:return str(error)
        self.server.live.request.side_effect=operate
        a,aa=self.pair();b,ba=self.pair();token='11'*16
        a.send({'id':1,'action':'tx-start','value':token});a.messages()
        b.send({'id':1,'action':'tx-start','value':'22'*16})
        self.assertEqual(next(m['status'] for m in b.messages() if m['type']=='reply'),409)
        b.close();self.clients.remove(b);time.sleep(.05);self.assertEqual(ptt.owner,token)
        # HTTP fallback releases A while its socket still remembers the old token.
        self.server.live.request('tx-stop',token);now[0]+=.01
        a.send({'id':2,'action':'tx-start','value':'33'*16});a.messages();self.assertEqual(ptt.owner,'33'*16)
        # A late old-token stop cannot release the new press.
        a.send({'id':3,'action':'tx-stop','value':token});a.messages();self.assertEqual(ptt.owner,'33'*16)
        a.close();self.clients.remove(a);time.sleep(.05);self.assertIsNone(ptt.owner)

    def test_late_audio_after_stop_keeps_connections_and_drops_old_payload(self):
        c,a=self.pair();control=next(iter(self.server.socket_sessions.values()));old='ab'*16
        c.send({'id':1,'action':'tx-start','value':old});c.messages()
        c.send({'id':2,'action':'tx-stop','value':old});c.messages()
        self.server.live.request.reset_mock()
        a.binary(bytes.fromhex(old)+bytes([0x55])*100);time.sleep(.08)
        self.assertFalse(control.closed)
        self.server.live.request.assert_not_called()
        c.send({'id':3,'action':'activity','value':'web'})
        self.assertEqual(next(m['status'] for m in c.messages() if m['type']=='reply'),200)

    def test_old_audio_after_fast_repress_does_not_release_new_ptt(self):
        from collections import deque
        from hashlib import sha256
        from softhead.live_head import LiveHead,Ptt
        head=object.__new__(LiveHead);head.allow_tx=True
        endpoint=Mock(online=True);ptt=Ptt(endpoint.send);now=[10.0]
        def operate(action,value):
            try:head.act(action,value,now[0],endpoint,ptt,deque(),'on',True)
            except ValueError as error:return str(error)
            finally:self.server.live.snapshot={**self.server.live.snapshot,'tx_session':ptt.session_id}
        self.server.live.request.side_effect=operate
        c,a=self.pair();control=next(iter(self.server.socket_sessions.values()));old='ab'*16;new='cd'*16
        c.send({'id':1,'action':'tx-start','value':old});c.messages()
        c.send({'id':2,'action':'tx-stop','value':old});c.messages();now[0]+=.01
        c.send({'id':3,'action':'tx-start','value':new});c.messages()
        a.binary(bytes.fromhex(old)+bytes([0x55])*100);time.sleep(.08)
        frame=bytes(range(100));a.binary(bytes.fromhex(new)+frame);time.sleep(.08)
        self.assertFalse(control.closed);self.assertEqual(ptt.owner,new)
        self.assertIn(frame,ptt.audio);self.assertNotIn(bytes([0x55])*100,ptt.audio)
        # HTTP fallback stops the press without removing its socket token first.
        self.server.live.request('tx-stop',new)
        a.binary(bytes.fromhex(new)+frame);time.sleep(.08)
        self.assertFalse(control.closed);self.assertIsNone(ptt.owner)
        self.assertNotEqual(self.server.live.snapshot['tx_session'],sha256(new.encode()).hexdigest())

    def test_actual_audio_timeout_remains_a_fatal_audio_error(self):
        c,a=self.pair();control=next(iter(self.server.socket_sessions.values()));token='ef'*16
        c.send({'id':1,'action':'tx-start','value':token});c.messages()
        self.server.live.request.side_effect=lambda action,value: 'PTT 已释放（音频上传中断超过 1.2 秒），请重新按下' if action=='tx-audio' else None
        a.binary(bytes.fromhex(token)+bytes([0x55])*100);time.sleep(.08)
        self.assertTrue(control.closed)

    def test_client_diagnostics_are_sanitized_and_never_execute_radio_actions(self):
        from unittest.mock import patch
        c=self.connect();c.messages();self.server.live.request.reset_mock()
        with patch('builtins.print') as output:
            c.send({'id':90,'diagnostic':{'event':'release','reason':'页面失焦',
                'session':'a'*32,'online':True,'elapsed_ms':123,'cookie':'private','audio':'private'}})
            c.messages(.1)
            records=[json.loads(call.args[0]) for call in output.call_args_list if call.args]
        record=next(x for x in records if x.get('event')=='client-diagnostic')
        self.assertEqual(record['details']['session'],'a'*8)
        self.assertNotIn('cookie',record['details']);self.assertNotIn('audio',record['details'])
        self.server.live.request.assert_not_called()

    def test_heartbeat_preserves_quiet_connection_without_radio_activity(self):
        c=self.connect();c.messages();messages=c.messages(5.1)
        self.assertTrue(any(m['type']=='heartbeat' for m in messages))
        self.assertFalse(any(m['type']=='state' for m in messages))
        self.server.live.request.assert_not_called()
