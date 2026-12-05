import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

PROJECT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('manager', PROJECT / 'app/manager.py')
manager = importlib.util.module_from_spec(spec)
spec.loader.exec_module(manager)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.config = Path(self.temp.name) / 'opencode.json'
        self.config.write_text('{"instructions": ["Keep me"], "mcp": {}}')
        self.config_patch = patch.object(manager, 'CONFIG', self.config)
        self.config_patch.start()
        self.reload_patch = patch.object(manager, 'reload_config', return_value=True)
        self.reload_patch.start()

    def tearDown(self):
        self.reload_patch.stop()
        self.config_patch.stop()
        self.temp.cleanup()

    def data(self, **changes):
        data = {'id': 'sample', 'name': 'Sample', 'url': 'http://127.0.0.1:9000/v1', 'protocol': 'chat', 'key': 'test-secret', 'models': ['model-one'], 'revision': manager.public_state()['revision']}
        data.update(changes)
        return data

    def test_save_preserves_settings_and_makes_private_backup(self):
        original = self.config.read_bytes()
        result = manager.save_provider(self.data(default=True))
        doc = json.loads(self.config.read_text())
        self.assertEqual(doc['instructions'], ['Keep me'])
        self.assertEqual(doc['model'], {'providerID': 'sample', 'model': 'model-one'})
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        backups = list(self.config.parent.glob('*provider-backup*'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), original)
        self.assertEqual(backups[0].stat().st_mode & 0o777, 0o600)
        self.assertNotIn('test-secret', json.dumps(result))

    def test_edit_retains_key_and_model_options(self):
        manager.save_provider(self.data())
        doc = json.loads(self.config.read_text())
        doc['providers']['sample']['models']['model-one']['limit'] = {'context': 12345}
        self.config.write_text(json.dumps(doc))
        manager.save_provider(self.data(editing=True, key=''))
        provider = json.loads(self.config.read_text())['providers']['sample']
        self.assertEqual(provider['settings']['apiKey'], 'test-secret')
        self.assertEqual(provider['models']['model-one']['limit']['context'], 12345)
        manager.save_provider(self.data(editing=True, key='', clearKey=True))
        self.assertNotIn('apiKey', json.loads(self.config.read_text())['providers']['sample']['settings'])

    def test_stale_write_and_duplicate_id_are_rejected(self):
        data = self.data()
        manager.save_provider(data)
        with self.assertRaises(ValueError):
            manager.save_provider(data)
        with self.assertRaises(ValueError):
            manager.save_provider(self.data())

    def test_invalid_and_legacy_config_are_not_overwritten(self):
        for raw in ['invalid-json', '{"provider": {}}', '{"providers": []}']:
            self.config.write_text(raw)
            with self.assertRaises(ValueError):
                manager.load_config()
            self.assertEqual(self.config.read_text(), raw)

    def test_protocols_and_invalid_urls(self):
        for protocol, package in manager.PROTOCOLS.items():
            manager.save_provider(self.data(id=protocol, protocol=protocol))
            self.assertEqual(json.loads(self.config.read_text())['providers'][protocol]['package'], package)
        for url in ['file:///tmp/test', 'https://name:pass@example.com', 'https://example.com?key=secret']:
            with self.assertRaises(ValueError):
                manager.validate_url(url)

    def test_saved_key_is_not_sent_to_changed_endpoint(self):
        manager.save_provider(self.data())
        seen = []
        class Mock(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                seen.append(self.headers.get('Authorization'))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"data": [{"id": "mock-model"}]}')
        server = ThreadingHTTPServer(('127.0.0.1', 0), Mock)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            data = self.data(url=f'http://127.0.0.1:{server.server_port}/v1', key='')
            self.assertEqual(manager.fetch_models(data)['models'], ['mock-model'])
            self.assertIsNone(seen[-1])
            data['key'] = 'explicit-test-key'
            manager.fetch_models(data)
            self.assertEqual(seen[-1], 'Bearer explicit-test-key')
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


class PackagingTests(unittest.TestCase):
    def test_default_install_starts_and_reinstall_preserves_files(self):
        with tempfile.TemporaryDirectory(prefix='provider-auto-install-') as td:
            home = Path(td)
            fake_bin = home / 'bin'
            fake_bin.mkdir()
            opener = fake_bin / 'xdg-open'
            opener.write_text('#!/bin/sh\nexit 0\n')
            opener.chmod(0o755)
            env = {**os.environ, 'HOME': td, 'XDG_DATA_HOME': str(home / 'data'), 'XDG_STATE_HOME': str(home / 'state'), 'XDG_CONFIG_HOME': str(home / 'config'), 'OPENCODE_PROVIDER_CLI': '/bin/true', 'PATH': str(fake_bin) + os.pathsep + os.environ.get('PATH', '')}
            env.pop('OPENCODE_PROVIDER_CONFIG', None)
            launcher = home / '.local/bin/opencode-providers'
            try:
                installed = subprocess.run(['bash', str(PROJECT / 'setup.sh')], env=env, capture_output=True, text=True, timeout=15)
                self.assertEqual(installed.returncode, 0, installed.stderr)
                self.assertIn('Running: http://127.0.0.1:', installed.stdout)
                again = subprocess.run(['bash', str(PROJECT / 'setup.sh'), 'install', '--no-start'], env=env, capture_output=True, text=True, timeout=15)
                self.assertEqual(again.returncode, 0, again.stderr)
                self.assertTrue(list((home / 'data/opencode-provider-manager').glob('manager.py.backup-*')))
                self.assertTrue(list(launcher.parent.glob('opencode-providers.backup-*')))
                config = home / 'config/opencode/opencode.json'
                config.parent.mkdir(parents=True)
                config.write_text('invalid JSON')
                status = subprocess.run([str(launcher), '--status'], env=env, capture_output=True, text=True, timeout=5)
                self.assertEqual(status.returncode, 0, status.stderr)
            finally:
                if launcher.exists():
                    subprocess.run([str(launcher), '--stop'], env=env, capture_output=True, timeout=5)
                info = home / 'state/opencode-provider-manager/instance.json'
                for _ in range(30):
                    if not info.exists():
                        break
                    time.sleep(.1)

    def test_install_launch_save_and_stop_from_path_with_spaces(self):
        with tempfile.TemporaryDirectory(prefix='provider package test ') as td:
            home = Path(td)
            env = {**os.environ, 'HOME': td, 'XDG_DATA_HOME': str(home / 'data files'), 'XDG_STATE_HOME': str(home / 'state files'), 'XDG_CONFIG_HOME': str(home / 'config files'), 'OPENCODE_PROVIDER_CLI': '/bin/true'}
            env.pop('OPENCODE_PROVIDER_CONFIG', None)
            result = subprocess.run(['bash', str(PROJECT / 'setup.sh'), 'install', '--no-start'], env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            launcher = home / '.local/bin/opencode-providers'
            self.assertTrue(os.access(launcher, os.X_OK))
            self.assertFalse((home / 'config files/opencode/opencode.json').exists())
            child = subprocess.Popen([str(launcher), '--no-open'], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                info_path = home / 'state files/opencode-provider-manager/instance.json'
                for _ in range(50):
                    if info_path.exists():
                        break
                    time.sleep(.1)
                info = json.loads(info_path.read_text())
                base = info['url']
                headers = {'X-Manager-Token': info['token']}
                with urlopen(base, timeout=3) as response:
                    self.assertIn('مدیریت پروایدرهای OpenCode', response.read().decode())
                    self.assertEqual(response.headers['Cache-Control'], 'no-store')
                with self.assertRaises(HTTPError) as error:
                    urlopen(base + 'api/providers', timeout=3)
                self.assertEqual(error.exception.code, 404)
                request = Request(base + 'api/providers', headers=headers)
                with urlopen(request, timeout=3) as response:
                    state = json.load(response)
                payload = {'id': 'packaging-test', 'name': 'Test', 'url': 'http://127.0.0.1:9/v1', 'protocol': 'chat', 'key': '', 'models': ['test-model'], 'revision': state['revision']}
                request = Request(base + 'api/save', data=json.dumps(payload).encode(), headers={**headers, 'Content-Type': 'application/json', 'Origin': base.rstrip('/')})
                with urlopen(request, timeout=3) as response:
                    self.assertTrue(json.load(response)['saved'])
                request = Request(base + 'api/save', data=b'{}', headers={**headers, 'Origin': 'https://example.com'})
                with self.assertRaises(HTTPError) as error:
                    urlopen(request, timeout=3)
                self.assertEqual(error.exception.code, 403)
                second = subprocess.run([str(launcher), '--no-open'], env=env, capture_output=True, text=True, timeout=5)
                self.assertEqual(second.returncode, 0, second.stderr)
                self.assertEqual(second.stdout.strip(), base)
                stop = subprocess.run([str(launcher), '--stop'], env=env, capture_output=True, text=True, timeout=5)
                self.assertEqual(stop.returncode, 0, stop.stderr)
                child.wait(timeout=5)
                self.assertFalse(info_path.exists())
            finally:
                if child.poll() is None:
                    child.terminate()
                    child.wait(timeout=5)
                child.communicate()


if __name__ == '__main__':
    unittest.main()
