import http.client
from pathlib import Path
from threading import Thread
import unittest
from functools import partial
from urllib.parse import urlencode

from softhead.config import setup
from softhead.server import DIST, PreviewHandler, PreviewServer


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.server = PreviewServer(('127.0.0.1', 0), partial(PreviewHandler, directory=str(DIST)))
        self.server.public_origin = 'https://radio.example.org'
        self.server.trusted_proxies = setup({'web': {'trusted_proxies': ['127.0.0.1']}}, Path('.'))[5]
        self.server.authorization = b'test-only-password'
        self.server.username = 'operator'
        self.server.live = None
        self.server.web_files = {path.name for path in DIST.iterdir() if path.is_file()}
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def request(self, path, *, cookie=None, login=None):
        headers = {'Host': 'radio.example.org', 'X-Softhead-Audio': '1'}
        method = 'GET'
        data = None
        if login is not None:
            method = 'POST'
            data = urlencode({'username': 'operator', 'password': login})
            headers.update(Origin='https://radio.example.org', **{'Content-Type': 'application/x-www-form-urlencoded'})
        if cookie:
            headers['Cookie'] = cookie
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        try:
            connection.request(method, path, data, headers)
            response = connection.getresponse()
            return response.status, response.headers, response.read()
        finally:
            connection.close()

    def test_form_login_and_shared_session(self):
        status, headers, body = self.request('/softhead/')
        self.assertEqual(status, 200)
        self.assertIn(b'autocomplete="current-password"', body)
        self.assertNotIn('WWW-Authenticate', headers)
        self.assertEqual(self.request('/softhead/debug/live/state')[0], 401)
        self.assertEqual(self.request('/softhead/?mode=live', login='wrong')[0], 401)
        status, headers, _ = self.request('/softhead/?mode=live', login='test-only-password')
        self.assertEqual(status, 303)
        self.assertEqual(headers['Location'], '/softhead/')
        self.assertIn('Secure; HttpOnly; SameSite=Lax', headers['Set-Cookie'])
        cookie = headers['Set-Cookie'].split(';', 1)[0]
        self.assertEqual(self.request('/softhead/debug/live/state', cookie=cookie)[0], 200)
        self.assertIn(b'IC-2730E', self.request('/softhead/', cookie=cookie)[2])
        self.assertEqual(self.request('/softhead/debug/panel-live.mjs', cookie=cookie)[0], 200)
        self.assertEqual(self.request('/softhead/debug/live/state', cookie=cookie + '0')[0], 401)

    def test_legacy_page_routes_return_to_live_root(self):
        for path in ['/softhead/?mode=live', '/softhead/?protocol=1', '/softhead/debug',
                     '/softhead/debug/', '/softhead/debug/live.html', '/softhead/live.html']:
            with self.subTest(path=path):
                status, headers, _ = self.request(path)
                self.assertEqual(status, 308)
                self.assertEqual(headers['Location'], '/softhead/')

    def test_default_page_has_live_bootstrap_and_no_simulation_or_debug_links(self):
        _, headers, _ = self.request('/softhead/', login='test-only-password')
        cookie = headers['Set-Cookie'].split(';', 1)[0]
        status, _, body = self.request('/softhead/', cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn(b'window.panelIsLive = true', body)
        self.assertIn(b'id="recordingLink"', body)
        self.assertNotIn(b'href="./debug/"', body)
        self.assertNotIn(b'?mode=live', body)
        self.assertNotIn(b'src="protocol-preview.mjs"', body)
        self.assertEqual(self.request('/softhead/protocol-preview.mjs', cookie=cookie)[0], 404)

    def test_mobile_login_returns_to_mobile_and_reuses_control_session(self):
        status, _, body = self.request('/softhead/mobile.html')
        self.assertEqual(status, 200)
        self.assertIn(b'autocomplete="current-password"', body)
        status, headers, _ = self.request('/softhead/mobile.html', login='test-only-password')
        self.assertEqual(status, 303)
        self.assertEqual(headers['Location'], '/softhead/mobile.html')
        cookie = headers['Set-Cookie'].split(';', 1)[0]
        status, _, body = self.request('/softhead/mobile.html', cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn(b'id="mobilePttDock"', body)
        self.assertEqual(self.request('/softhead/debug/live/state', cookie=cookie)[0], 200)

    def test_audio_without_denoise_parameter_is_raw_and_parameter_selects_speex(self):
        from threading import Event
        from types import SimpleNamespace
        from unittest.mock import Mock, patch

        _, headers, _ = self.request('/softhead/?mode=live', login='test-only-password')
        cookie = headers['Set-Cookie'].split(';', 1)[0]
        for denoised in (False, True):
            with self.subTest(denoised=denoised):
                stop = Event()
                frame = bytes([0xa0]) * 100
                class Queue:
                    def get(self, timeout):
                        stop.set()
                        return frame
                listeners = Mock()
                listeners.subscribe.return_value = Queue()
                head = SimpleNamespace(audio=listeners, stop_event=stop)
                self.server.live = SimpleNamespace(active=head, expire_idle=lambda: None)
                processor = Mock()
                processor.flush.return_value = []
                processor.push.return_value = [bytes([0xb0]) * 100]
                with patch('softhead.server.SpeexDenoise', return_value=processor) as factory:
                    path = '/softhead/debug/audio' + ('?denoise=speex&suppression=-18' if denoised else '')
                    status, _, body = self.request(path, cookie=cookie)
                    self.assertEqual(status, 200)
                    self.assertEqual(body, b'\x01' + (bytes([0xb0]) * 100 if denoised else frame))
                    if denoised:
                        factory.assert_called_once_with(-18)
                        processor.push.assert_called_once_with(frame)
                        processor.close.assert_called_once()
                    else:
                        factory.assert_not_called()
                        processor.push.assert_not_called()
                listeners.unsubscribe.assert_called_once()

    def test_denoise_tail_is_sent_after_idle_without_another_packet(self):
        from queue import Empty
        from threading import Event
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        _, headers, _ = self.request('/softhead/', login='test-only-password')
        cookie = headers['Set-Cookie'].split(';', 1)[0]
        stop = Event()
        class Queue:
            calls = 0
            def get(self, timeout):
                self.calls += 1
                if self.calls == 1:
                    return bytes([0xa0])*100
                stop.set()
                raise Empty()
        listeners = Mock(); listeners.subscribe.return_value = Queue()
        head = SimpleNamespace(audio=listeners, stop_event=stop)
        self.server.live = SimpleNamespace(active=head, expire_idle=lambda: None)
        processor = Mock(); processor.push.return_value = []
        processor.flush.side_effect = [[bytes([0xb0])*100], []]
        with patch('softhead.server.SpeexDenoise', return_value=processor):
            status, _, body = self.request('/softhead/debug/audio?denoise=speex', cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(body, b'\x01'+bytes([0xb0])*100)
        self.assertEqual(processor.flush.call_count, 2)
        processor.close.assert_called_once()
        listeners.unsubscribe.assert_called_once()

    def test_configurable_distinct_device_identity(self):
        options = {'enabled': True, 'host': 'nrl.example.org', 'callsign': 'N0CALL',
                   'client_ssid': 19, 'host_ssid': 5, 'hardware_panel_ssids': [6]}
        identity = setup({'nrl': options}, Path('.'))[-1]
        self.assertEqual((identity.callsign, identity.ssid), ('N0CALL', 19))
        with self.assertRaises(ValueError):
            setup({'nrl': {**options, 'client_ssid': 5}}, Path('.'))
