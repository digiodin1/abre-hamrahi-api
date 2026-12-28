"""HTTP trust-boundary tests use an isolated loopback server and synthetic files."""
import json
import http.client
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

from hamrahi_backup.engine import BackupError, BackupManager
from hamrahi_backup.server import PanelServer
from test_engine import FakeCloud


class PanelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.engine = BackupManager(Path(self.temp.name), FakeCloud())
        self.server = PanelServer(self.engine, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.engine.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def request(self, path, data=None, headers=None):
        req = urllib.request.Request(self.base + path, data=data, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.headers, error.read()

    def test_fonts_are_bundled_and_served_locally_with_font_csp(self):
        for name in ('iransansx-regular.woff2', 'iransansx-bold.woff2'):
            with self.subTest(font=name):
                status, headers, body = self.request('/' + name)
                self.assertEqual(status, 200)
                self.assertEqual(headers['Content-Type'], 'font/woff2')
                self.assertEqual(body[:4], b'wOF2')
                self.assertIn("font-src 'self'", headers['Content-Security-Policy'])
        status, headers, body = self.request('/fonts.css')
        self.assertEqual(status, 200)
        self.assertIn(b'IRANSansX', body)
        self.assertNotIn(b'https://', body)

    def test_folder_schedule_endpoint_saves_during_upload_and_rejects_cross_site(self):
        source = Path(self.temp.name) / 'source'
        source.mkdir()
        self.engine.save_config(self.engine.config | {'folders': [{'path': str(source)}]})
        identifier = self.engine.config['folders'][0]['id']
        payload = json.dumps({'job': identifier, 'syncMode': 'daily', 'dailyTime': '05:25'}).encode()
        endpoint = '/api/backup/folder-schedule'
        self.engine.state['busy'] = True
        with self.engine.work_lock:
            self.assertEqual(self.post(payload, {}, endpoint)[0], 403)
            status, _, response = self.post(payload, path=endpoint)
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(response)['saved'])
        self.assertTrue(self.engine.state['busy'])
        self.assertEqual(self.engine.config['folders'][0]['syncMode'], 'daily')

    def post(self, data, headers=None, path='/api/backup/config'):
        if headers is None:
            headers = {
            'Content-Type': 'application/json', 'Origin': self.base,
            'X-Abr-Hamrahi-CSRF': self.server.csrf,
            }
        return self.request(path, data, headers)

    def test_packaged_assets_and_security_headers(self):
        for path, mime in [('/', 'text/html'), ('/backup.js', 'text/javascript'),
                           ('/backup.css', 'text/css'), ('/api/backup', 'application/json')]:
            with self.subTest(path=path):
                status, headers, body = self.request(path)
                self.assertEqual(status, 200)
                self.assertTrue(headers['Content-Type'].startswith(mime))
                self.assertEqual(int(headers['Content-Length']), len(body))
                self.assertEqual(headers['Cache-Control'], 'no-store')
                self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
                self.assertEqual(headers['X-Frame-Options'], 'DENY')
                self.assertEqual(headers['Cross-Origin-Resource-Policy'], 'same-origin')
                self.assertEqual(headers['Permissions-Policy'], 'camera=(), microphone=(), geolocation=()')
                self.assertIn("frame-ancestors 'none'", headers['Content-Security-Policy'])
                self.assertNotIn('Access-Control-Allow-Origin', headers)
        state = json.loads(self.request('/api/backup')[2])
        self.assertEqual(state['csrfToken'], self.server.csrf)
        self.assertNotIn('test-access', json.dumps(state))

    def test_cross_site_dns_rebinding_and_missing_csrf_rejected(self):
        good = {'Content-Type': 'application/json', 'Origin': self.base,
            'X-Abr-Hamrahi-CSRF': self.server.csrf}
        for headers in [{}, good | {'X-Abr-Hamrahi-CSRF': 'invalid-token'},
                        good | {'Origin': 'https://evil.example'},
                        good | {'Host': 'evil.example'},
                        good | {'Sec-Fetch-Site': 'cross-site'}]:
            with self.subTest(headers=headers):
                self.assertEqual(self.post(b'{}', headers)[0], 403)
        self.assertEqual(self.request('/api/backup', headers={'Host': 'evil.example'})[0], 403)
        self.assertEqual(self.request('/api/backup', headers={'Origin': 'https://evil.example'})[0], 403)

    def test_no_path_traversal_or_runtime_file_download(self):
        for path in ['/../engine.py', '/%2e%2e/engine.py', '/session.bin',
                     '/api/inventory', '/.backup/config.json', '/backup.js?file=secret']:
            self.assertEqual(self.request(path)[0], 404)

    def test_browser_state_requests_must_come_from_the_panel(self):
        for mode in ('navigate', 'no-cors'):
            self.assertEqual(self.request('/api/backup', headers={'Sec-Fetch-Mode': mode})[0], 403)
        self.assertEqual(self.request('/api/backup', headers={'Sec-Fetch-Mode': 'cors',
                                                              'Sec-Fetch-Site': 'same-origin'})[0], 200)
        other_alias = self.base.replace('127.0.0.1', 'localhost')
        self.assertEqual(self.request('/api/backup', headers={'Origin': other_alias})[0], 403)

    def test_ambiguous_settings_are_rejected_without_applying_them(self):
        before = self.engine.public()['config']
        for body in (b'{"automatic":false,"automatic":true}', b'{"folders":[{"enabled":false,"enabled":true}]}',
                     b'{"settleSeconds":NaN}', b'{"maxFileMiB":Infinity}'):
            self.assertEqual(self.post(body)[0], 400)
        self.assertEqual(self.engine.public()['config'], before)

    def test_body_limits_types_and_errors_do_not_change_settings(self):
        before = self.engine.public()['config']
        for body in [b'{', b'[]', b'null', b'\xff']:
            self.assertEqual(self.post(body)[0], 400)
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        connection.request('POST', '/api/backup/config', body=b'', headers={
            'Content-Type': 'application/json', 'Origin': self.base,
            'X-Abr-Hamrahi-CSRF': self.server.csrf, 'Content-Length': '65537'})
        self.assertEqual(connection.getresponse().status, 413)
        connection.close()
        headers = {'Content-Type': 'text/plain', 'Origin': self.base, 'X-Abr-Hamrahi-CSRF': self.server.csrf}
        self.assertEqual(self.post(b'{}', headers)[0], 415)
        self.assertEqual(self.engine.public()['config'], before)
        self.assertEqual(self.post(b'{}', path='/api/backup/not-real')[0], 404)

    def test_valid_config_and_offline_preview(self):
        source = Path(self.temp.name) / 'source'
        source.mkdir()
        (source / 'hello.txt').write_text('synthetic sample')
        config = self.engine.public()['config'] | {'settleSeconds': 0,
                                                  'folders': [{'path': str(source), 'name': 'Example'}]}
        self.assertEqual(self.post(json.dumps(config).encode())[0], 200)
        self.engine.client.connection = lambda: self.fail('Preview contacted cloud')
        self.assertEqual(self.post(b'{}', path='/api/backup/preview')[0], 200)
        self.assertTrue(self.engine.work_lock.acquire(timeout=5))
        self.engine.work_lock.release()
        self.assertEqual(self.engine.state['lastResult']['uploaded'], 1)

    def test_server_is_bound_to_ipv4_loopback(self):
        self.assertEqual(self.server.server_address[0], '127.0.0.1')

    def test_shutdown_requires_explicit_confirmation_and_local_csrf(self):
        path = '/api/backup/shutdown'
        before = self.engine.public()['config']
        self.assertEqual(self.request(path)[0], 404)
        self.assertEqual(self.post(b'{"confirm":true}', {}, path)[0], 403)
        cross_site = {'Content-Type': 'application/json', 'Origin': 'https://evil.example',
                      'X-Abr-Hamrahi-CSRF': self.server.csrf}
        self.assertEqual(self.post(b'{"confirm":true}', cross_site, path)[0], 403)
        for body in [b'{}', b'{"confirm":false}', b'{"confirm":1}', b'{"confirm":"true"}']:
            self.assertEqual(self.post(body, path=path)[0], 400)
        self.assertFalse(self.server.exit_requested.is_set())
        self.assertFalse(self.engine.shutdown.is_set())
        self.assertEqual(self.post(b'{"confirm":true}', path=path)[0], 200)
        self.thread.join(timeout=3)
        self.assertFalse(self.thread.is_alive())
        self.assertTrue(self.engine.shutdown.is_set())
        self.assertTrue(self.engine.stop.is_set())
        self.assertEqual(self.engine.public()['config'], before)
        self.assertEqual(self.engine.client.tokens['access'], 'test-access')
        with self.assertRaises(BackupError):
            self.engine.start('preview')
        with self.assertRaises(BackupError):
            self.engine.browse()

    def test_shutdown_rejects_open_folder_chooser_and_can_be_retried(self):
        with self.engine.browse_lock:
            self.assertEqual(self.post(b'{"confirm":true}', path='/api/backup/shutdown')[0], 409)
        self.assertFalse(self.server.exit_requested.is_set())
        self.assertEqual(self.post(b'{"confirm":true}', path='/api/backup/shutdown')[0], 200)
        self.thread.join(timeout=3)
        self.assertFalse(self.thread.is_alive())

    def test_shutdown_cancels_busy_run_and_preserves_completed_files(self):
        source = Path(self.temp.name) / 'source'
        source.mkdir()
        for name in ['a.txt', 'b.txt', 'c.txt']:
            (source / name).write_text('synthetic ' + name)
        self.engine.save_config(self.engine.config | {'settleSeconds': 0,
                                      'folders': [{'path': str(source)}]})
        entered, release = threading.Event(), threading.Event()
        committed = threading.Event()
        update = self.engine.update
        def observe(**values):
            update(**values)
            if values.get('uploaded') == 1:
                committed.set()
        self.engine.update = observe
        snapshot = self.engine.snapshot
        def staged(path, target):
            if path.name != 'a.txt':
                if not committed.wait(5):
                    raise RuntimeError('first file was not committed')
                entered.set()
                if not release.wait(5):
                    raise RuntimeError('test worker was not released')
            return snapshot(path, target)
        with patch.object(self.engine, 'snapshot', side_effect=staged):
            self.engine.start('sync')
            try:
                self.assertTrue(entered.wait(5))
                self.assertTrue(self.engine.state['busy'])
                self.assertEqual(self.post(b'{"confirm":true}', path='/api/backup/shutdown')[0], 200)
            finally:
                release.set()
            self.assertTrue(self.engine.work_lock.acquire(timeout=5))
            self.engine.work_lock.release()
        result = self.engine.state['lastResult']
        self.assertFalse(result['ok'])
        rows = self.engine.items({'run': result['id']})['items']
        self.assertEqual({Path(x['path']).name: x['status'] for x in rows},
                         {'a.txt': 'ok', 'b.txt': 'error', 'c.txt': 'error'})
        self.assertEqual(self.engine.client.uploads, 1)
