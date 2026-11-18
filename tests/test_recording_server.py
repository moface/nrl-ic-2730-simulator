"""Exercise single-station recording routes without touching a live radio."""
import http.client
import json
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import Mock

from softhead.recording import Recorder
from softhead.server import DIST, PreviewHandler, PreviewServer


class RecordingServerTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.name = 'N0CALL-3_2026-11-18_12_119.000.mp3'
        self.old_name = '2026-11-17_10_145.500.mp3'
        self.audio = bytes(range(256)) * 12
        for name in (self.name, self.old_name):
            Path(self.directory.name, name).write_bytes(self.audio)
        self.server = PreviewServer(('127.0.0.1', 0), partial(PreviewHandler, directory=str(DIST)))
        self.server.public_origin = None
        self.server.trusted_proxies = []
        self.server.allowed_hosts = set()
        self.server.loopback_hosts = {f'127.0.0.1:{self.server.server_port}'}
        self.server.web_files = {path.name for path in DIST.iterdir() if path.is_file()}
        self.server.recorder = Recorder(self.directory.name)
        self.server.live = Mock(active=None, identity=Mock(callsign='N0CALL', ssid=3), host_ssid=0)
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def request(self, path, body=None, headers=None, method=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        request_headers = {'X-Softhead-Audio': '1', **(headers or {})}
        if body is not None:
            body = json.dumps(body)
            request_headers.update({'Origin': f'http://127.0.0.1:{self.server.server_port}',
                                    'Content-Type': 'application/json'})
        try:
            conn.request(method or ('POST' if body is not None else 'GET'), path, body, request_headers)
            response = conn.getresponse()
            return response.status, response.headers, response.read()
        finally:
            conn.close()

    def test_state_lists_prefixed_and_legacy_files_without_profiles(self):
        code, headers, data = self.request('/softhead/debug/recordings/state')
        self.assertEqual(code, 200)
        state = json.loads(data)
        self.assertEqual(state['station'], 'N0CALL-3')
        self.assertEqual(state['dates'], ['2026-11-17', '2026-11-18'])
        self.assertEqual({f['name'] for f in state['files']}, {self.name, self.old_name})
        self.assertTrue(all(f['duration'] > 0 for f in state['files']))
        self.assertNotIn('profiles', state)
        self.assertFalse(state['network_enabled'])

    def test_range_and_head_playback(self):
        for name in (self.name, self.old_name):
            route = '/softhead/debug/recordings/file/' + name
            code, headers, data = self.request(route, headers={'Range': 'bytes=10-19'})
            self.assertEqual(code, 206)
            self.assertEqual(data, self.audio[10:20])
            code, headers, data = self.request(route, method='HEAD')
            self.assertEqual(code, 200)
            self.assertEqual(int(headers['Content-Length']), len(self.audio))
            self.assertEqual(data, b'')

    def test_delete_only_selected_file_and_block_active_writer(self):
        self.server.recorder.writing.add(self.name)
        route = '/softhead/debug/recordings/delete'
        self.assertEqual(self.request(route, {'name': self.name})[0], 409)
        self.server.recorder.writing.clear()
        self.assertEqual(self.request(route, {'name': self.name})[0], 200)
        self.assertFalse(Path(self.directory.name, self.name).exists())
        self.assertTrue(Path(self.directory.name, self.old_name).exists())
        self.assertEqual(self.request(route, {'name': self.name})[0], 404)
        self.assertEqual(self.request(route, {'name': '../config.toml'})[0], 400)

    def test_recording_toggle_and_removed_profile_route(self):
        self.assertEqual(self.request('/softhead/debug/recordings/state', {'enabled': False})[0], 200)
        self.assertEqual(self.request('/softhead/debug/recordings/state', {'enabled': 'yes'})[0], 400)
        self.assertEqual(self.request('/softhead/debug/live/profile', {'profile': 'other'})[0], 404)
