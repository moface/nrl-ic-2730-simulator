import http.client
import json
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
import softhead.server as core
from softhead.extensions import Extension, load_extension


class ExtensionTests(unittest.TestCase):
    def test_disabled_by_default_and_configuration_passthrough(self):
        ext = load_extension({}, Path('.'), core)
        self.assertIs(type(ext), Extension)
        self.assertIsNone(ext.client)
        self.assertEqual(ext.assets, {})
        config = {'custom_settings': {'sample': {}}}
        self.assertIs(ext.prepare_config(config), config)

    def test_explicit_extension_fails_closed(self):
        for options in ({}, {'module': '../private'}, {'module': 'nonexistent_softhead_extension'},
                        {'module': 'valid_name', 'path': '/nonexistent-softhead-plugins'}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                load_extension({'extension': options}, Path('.'), core)

    def test_local_extension_contract_and_asset_validation(self):
        import sys
        with TemporaryDirectory() as folder:
            path = Path(folder)
            module = path / 'sample_softhead_extension.py'
            module.write_text('from softhead.extensions import Extension\n'
                              'def create_extension(config, directory, core):\n'
                              '    result = Extension()\n'
                              '    result.assets = {"../unsafe": directory / "sample_softhead_extension.py"}\n'
                              '    return result\n')
            try:
                with self.assertRaisesRegex(ValueError, '静态资源'):
                    load_extension({'extension': {'module': module.stem, 'path': str(path)}}, path, core)
            finally:
                sys.modules.pop(module.stem, None)
                if str(path) in sys.path: sys.path.remove(str(path))

    def test_default_extension_descriptor_is_empty(self):
        server = core.PreviewServer(('127.0.0.1', 0), partial(core.PreviewHandler, directory=str(core.DIST)))
        server.public_origin = None
        server.trusted_proxies = []
        server.allowed_hosts = set()
        server.loopback_hosts = {f'127.0.0.1:{server.server_port}'}
        server.live = None
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
        try:
            connection.request('GET', '/softhead/debug/extension', headers={'X-Softhead-Audio': '1'})
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(json.loads(response.read()), {'client': None, 'stylesheet': None})
        finally:
            connection.close(); server.shutdown(); server.server_close(); thread.join()
