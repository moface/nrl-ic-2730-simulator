import http.client
import json
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock, Thread
import unittest
from unittest.mock import Mock
from urllib.parse import urlencode

from softhead.config import setup, operator_auth
from softhead.server import DIST, PreviewHandler, PreviewServer


class OperatorAuthTests(unittest.TestCase):
    def test_default_and_file_configuration(self):
        self.assertEqual(operator_auth({}, Path('.')), ('operator', b'operator'))
        with TemporaryDirectory() as folder:
            p=Path(folder);(p/'password').write_text('custom-password\n')
            self.assertEqual(operator_auth({'operator_auth':{'username':'operator','password_file':'password'}},p),('operator',b'custom-password'))
        for opts in ({'password':'1234'},):
            with self.assertRaises(ValueError):operator_auth({'operator_auth':opts},Path('.'))


class OperatorApiTests(unittest.TestCase):
    def setUp(self):
        self.server=PreviewServer(('127.0.0.1',0),partial(PreviewHandler,directory=str(DIST)))
        s=self.server;s.public_origin='https://radio.example.org';s.trusted_proxies=setup({'web':{'trusted_proxies':['127.0.0.1']}},Path('.'))[5]
        s.allowed_hosts=set();s.loopback_hosts=set();s.authorization=b'operator';s.username='admin'
        s.web_files={p.name for p in DIST.iterdir() if p.is_file()}
        s.live=Mock(active=None,snapshot={'online':True,'network_enabled':True,'power':'on','flags':[['MAIN'],[]],'lcd':['4385OOO001','4393OOO051']})
        s.live.request.return_value=None
        self.thread=Thread(target=s.serve_forever,daemon=True);self.thread.start();self.addCleanup(self.close)

    def close(self):
        self.server.shutdown();self.server.server_close();self.thread.join()

    def request(self,path,body=None,cookie=None,form=False):
        headers={'Host':'radio.example.org','Origin':'https://radio.example.org','X-Softhead-Audio':'1'}
        if cookie:headers['Cookie']=cookie
        data=None
        if body is not None:
            headers['Content-Type']='application/x-www-form-urlencoded' if form else 'application/json'
            data=urlencode(body).encode() if form else json.dumps(body).encode()
        c=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=4)
        try:
            c.request('POST' if body is not None else 'GET',path,data,headers)
            r=c.getresponse();return r.status,r.headers,r.read()
        finally:c.close()

    def login(self):
        status,headers,_=self.request('/softhead/operator.html',{'username':'operator','password':'operator'},form=True)
        self.assertEqual(status,303);self.assertEqual(headers['Location'],'/softhead/operator.html')
        cookie=headers['Set-Cookie'].split(';',1)[0];self.assertTrue(cookie.startswith('softhead_operator_session='))
        return cookie

    def test_independent_login_and_main_credentials_cannot_be_substituted(self):
        status,_,body=self.request('/softhead/operator.html');self.assertEqual(status,200);self.assertIn('IC-2730E-主控端'.encode(),body)
        self.assertEqual(self.request('/softhead/operator/live/state')[0],401)
        self.assertNotIn(b'name="username"',body)
        cookie=self.login()
        self.assertEqual(self.request('/softhead/operator/live/state',cookie=cookie)[0],200)
        self.assertEqual(self.request('/softhead/debug/live/state',cookie=cookie)[0],401)
        forged=cookie.replace('softhead_operator_session=','softhead_session=')
        self.assertEqual(self.request('/softhead/debug/live/state',cookie=forged)[0],401)
        status,h,_=self.request('/softhead/?mode=live',{'username':'admin','password':'operator'},form=True)
        self.assertEqual(status,303)
        main=h['Set-Cookie'].split(';',1)[0].replace('softhead_session=','softhead_operator_session=')
        self.assertEqual(self.request('/softhead/operator/live/state',cookie=main)[0],401)

    def test_allowed_state_assets_and_ptt_without_full_panel_permissions(self):
        cookie=self.login()
        for f in ['operator.html','operator.css','operator.mjs','operator-display.mjs','lcd-render.mjs','head-protocol.mjs','receive-audio.mjs','ptt-controls.mjs','mic-worklet.js','playback-worklet.js']:
            path='/softhead/operator.html' if f=='operator.html' else '/softhead/operator/'+f
            self.assertEqual(self.request(path,cookie=cookie)[0],200,f)
        status,_,data=self.request('/softhead/operator/live/state',cookie=cookie)
        state=json.loads(data);self.assertEqual(status,200)
        for action,value in [('power','off'),('network','off'),('key','left-main'),('dial','left-up'),('volume-left',10)]:
            self.assertEqual(self.request('/softhead/operator/live/action',{'action':action,'value':value},cookie)[0],403,action)
        for path in ['live/configuration','recordings/delete','recordings/state']:
            self.assertEqual(self.request('/softhead/operator/'+path,{'profile':'test'},cookie)[0],403,path)
        for path in ['app.js','unknown-api','../debug/live/state']:
            self.assertEqual(self.request('/softhead/operator/'+path,cookie=cookie)[0],403,path)
        self.server.live.request.assert_not_called();self.server.live.set_network.assert_not_called()
        self.assertEqual(self.request('/softhead/operator/live/action', {'action': 'display-poll', 'value': 'on-sync'}, cookie)[0], 403)
        self.server.live.request.assert_not_called()
        self.assertEqual(self.request('/softhead/operator/live/action',{'action':'tx-start','value':'a'*32},cookie)[0],200)
        self.server.live.request.assert_called_once_with('tx-start','a'*32)
        self.assertEqual(self.request('/softhead/operator/live/action',{'action':'tx-stop','value':'b'*32},cookie)[0],200)
        self.server.live.request.assert_called_with('tx-stop','b'*32)

    def test_password_only_login_and_wrong_password(self):
        status,headers,_=self.request('/softhead/operator.html',{'password':'operator'},form=True)
        self.assertEqual(status,303)
        cookie=headers['Set-Cookie'].split(';',1)[0]
        self.assertEqual(self.request('/softhead/operator/live/state',cookie=cookie)[0],200)
        self.assertEqual(self.request('/softhead/operator.html',{'password':'incorrect'},form=True)[0],401)
        self.assertEqual(self.request('/softhead/?mode=live',{'password':'operator'},form=True)[0],303)
        # Older cached login forms still work; usernames no longer affect authorization.
        self.assertEqual(self.request('/softhead/?mode=live',{'username':'old-name','password':'operator'},form=True)[0],303)

    def test_recording_indicator_is_read_only_and_does_not_list_files(self):
        from types import SimpleNamespace
        recorder=SimpleNamespace(enabled=False,writing=set(),error=None,status=Mock(side_effect=AssertionError('No file scan for status')))
        self.server.recorder=recorder
        cookie=self.login()
        _, headers, _ = self.request('/softhead/', {'password':'operator'}, form=True)
        panel_cookie = headers['Set-Cookie'].split(';', 1)[0]
        for enabled,writing,error in [(False,set(),None),(True,set(),None),(True,{'test.mp3'},None),(False,set(),'encoder failed')]:
            recorder.enabled,recorder.writing,recorder.error=enabled,writing,error
            code,_,body=self.request('/softhead/operator/live/state',cookie=cookie)
            self.assertEqual(code,200)
            self.assertEqual(json.loads(body)['recording'],{'enabled':enabled,'active':bool(enabled and writing),'error':bool(error)})
            panel_code, _, panel_body = self.request('/softhead/debug/live/state', cookie=panel_cookie)
            self.assertEqual(panel_code, 200)
            self.assertEqual(json.loads(panel_body)['recording'], json.loads(body)['recording'])
        self.server.live=None
        self.assertIn('recording',json.loads(self.request('/softhead/operator/live/state',cookie=cookie)[2]))
        recorder.status.assert_not_called()
        self.assertEqual(self.request('/softhead/operator/recordings/state',{'enabled':True},cookie)[0],403)

    def test_password_change_invalidates_only_operator_session(self):
        cookie=self.login();self.server.operator_authorization=b'changed-password'
        self.assertEqual(self.request('/softhead/operator/live/state',cookie=cookie)[0],401)
        self.assertEqual(self.server.authorization,b'operator')

if __name__=='__main__':unittest.main()
