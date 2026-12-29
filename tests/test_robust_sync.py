"""Regression tests for the failure modes that stopped nightly syncs."""
import io
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

from hamrahi_backup import engine as cb
from hamrahi_backup.layout import CloudLayout
from test_engine import FakeCloud, Response


def page_result(offset, count, total, page=1000):
    rows = []
    for number in range(offset, min(total, offset + page)):
        rows.append({'id': number + 1, 'name': 'item-%06d' % number, 'parent': 7, 'key': 'object', 'size': 10})
    following = offset + page < count
    return {'count': count, 'results': rows, 'next': ('next' if following else None)}


class ParallelListingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='.listing-test-')
        self.base = Path(self.temp.name)
        self.client = cb.HamrahiClient(self.base)

    def tearDown(self):
        self.temp.cleanup()

    def test_last_parallel_wave_never_asks_past_the_announced_count(self):
        requested = []

        def api(method, path, *args, **kwargs):
            offset = int(path.rsplit('offset=', 1)[1])
            requested.append(offset)
            if offset >= 7300:
                raise cb.BackupError('past end of listing', 500)
            return page_result(offset, 7300, 7300)

        self.client._json_once = api
        with patch.object(cb.time, 'sleep'):
            self.assertEqual(len(self.client.list_tree(7)), 7300)
        self.assertEqual(sorted(requested), list(range(0, 8000, 1000)))

    def test_count_too_high_cannot_invalidate_a_completed_listing(self):
        def api(method, path, *args, **kwargs):
            offset = int(path.rsplit('offset=', 1)[1])
            if offset >= 2000:
                raise cb.BackupError('no such page', 500)
            return page_result(offset, 2000, 2000) | {'count': 9000}

        self.client._json_once = api
        with patch.object(cb.time, 'sleep'):
            self.assertEqual(len(self.client.list_tree(7)), 2000)

    def test_truncated_download_retries_with_fresh_url_but_wrong_content_fails(self):
        metadata = {'id': 7, 'download_url': 'https://storage.example.org/test'}
        digest = hashlib.sha256(b'correct').hexdigest()
        with patch.object(cb, 'check_transfer_url'), patch.object(cb.time, 'sleep'), \
                patch.object(self.client, '_json', return_value=metadata) as refresh, \
                patch.object(self.client.opener, 'open', side_effect=[
                    Response(b'cor'), Response(b'correct'), Response(b'invalid')]) as opened:
            self.client.verify(7, digest, 7, metadata=metadata)
            self.assertEqual(refresh.call_count, 1)
            with self.assertRaisesRegex(cb.BackupError, 'SHA-256'):
                self.client.verify(7, digest, 7, metadata=metadata)
            self.assertEqual(opened.call_count, 3)

    def test_only_empty_session_server_errors_get_the_special_retry_policy(self):
        source = self.base / 'source'
        for content, status, expected in [(b'', 502, True), (b'content', 502, False),
                                          (b'', 401, False), (b'', 429, False)]:
            source.write_bytes(content)
            with patch.object(self.client, 'start_upload', side_effect=cb.BackupError('test', status)):
                with self.assertRaises(cb.BackupError) as captured:
                    self.client.upload(source, source.name, 7)
            self.assertEqual(isinstance(captured.exception, cb.EmptyUploadUnavailable), expected)
            self.assertEqual(captured.exception.status, status)

    def test_all_pages_are_collected_in_cloud_order(self):
        seen = []
        def api(method, path, *args, **kwargs):
            offset = int(path.rsplit('offset=', 1)[1])
            seen.append(offset)
            return page_result(offset, 5000, 5000)
        self.client._json_once = api
        items = self.client.list_tree(7)
        self.assertEqual(len(items), 5000)
        self.assertEqual([item['name'] for item in items[:3]], ['item-000000', 'item-000001', 'item-000002'])
        self.assertEqual(items[-1]['name'], 'item-004999')
        self.assertEqual(sorted(seen), [0, 1000, 2000, 3000, 4000])

    def test_a_transient_server_error_is_retried_instead_of_aborting(self):
        failures = {'done': False}
        def api(method, path, *args, **kwargs):
            offset = int(path.rsplit('offset=', 1)[1])
            if offset == 2000 and not failures['done']:
                failures['done'] = True
                raise cb.BackupError('server hiccup', 500)
            return page_result(offset, 5000, 5000)
        self.client._json_once = api
        with patch.object(cb.time, 'sleep'):
            items = self.client.list_tree(7)
        self.assertEqual(len(items), 5000)
        self.assertTrue(failures['done'])

    def test_an_underestimated_count_still_reads_the_tail(self):
        def api(method, path, *args, **kwargs):
            offset = int(path.rsplit('offset=', 1)[1])
            return page_result(offset, 3000, 3000)
        self.client._json_once = api
        items = self.client.list_tree(7)
        self.assertEqual(len(items), 3000)

    def test_an_overestimated_count_stops_at_the_real_last_page(self):
        calls = []
        def api(method, path, *args, **kwargs):
            offset = int(path.rsplit('offset=', 1)[1])
            calls.append(offset)
            return page_result(offset, 2000, 2000)
        self.client._json_once = api
        items = self.client.list_tree(7)
        self.assertEqual(len(items), 2000)
        self.assertNotIn(9000, calls)

    def test_a_persistent_failure_names_the_failing_endpoint(self):
        def api(method, path, *args, **kwargs):
            offset = int(path.rsplit('offset=', 1)[1])
            if offset == 1000:
                raise cb.BackupError('provider failed', 500)
            return page_result(offset, 3000, 3000)
        self.client._json_once = api
        with patch.object(cb.time, 'sleep'), self.assertRaises(cb.BackupError) as error:
            self.client.list_tree(7)
        self.assertIn('v2/flat/list-objects', str(error.exception))
        self.assertNotIn('offset', str(error.exception))

    def test_http_errors_record_a_sanitized_endpoint(self):
        self.client.tokens = {'access': 'synthetic-access', 'refresh': 'synthetic-refresh'}
        def opened(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 500, 'bad', {}, io.BytesIO(b'{}'))
        self.client.opener.open = opened
        with patch.object(cb.time, 'sleep'), self.assertRaises(cb.BackupError):
            self.client._json('GET', 'v2/flat/list-objects/?parent=1&offset=0')
        health = self.client.health()
        self.assertEqual(health['lastError']['status'], 502)
        self.assertEqual(health['lastError']['endpoint'], 'v2/flat/list-objects/')
        self.assertNotIn('parent=1', json.dumps(health))

    def test_persistent_http_500_has_one_page_retry_budget(self):
        self.client.tokens = {'access': 'synthetic-access', 'refresh': 'synthetic-refresh'}
        def opened(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 500, 'bad', {}, io.BytesIO(b'{}'))
        with patch.object(self.client.opener, 'open', side_effect=opened) as request, patch.object(cb.time, 'sleep'):
            with self.assertRaises(cb.BackupError):
                self.client.list_tree(7)
        self.assertEqual(request.call_count, self.client.LIST_RETRIES)

    def test_malformed_page_still_fails_closed(self):
        self.client._json_once = lambda *a, **k: {'count': 1, 'results': [{'id': 'not-int', 'name': 'x'}], 'next': None}
        with self.assertRaises(cb.BackupError):
            self.client.list_tree(7)


class LayoutDegradeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='.layout-test-')
        self.base = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def client(self, tree=None, fail=False):
        class Client:
            def list_tree(self, parent, progress=None):
                if fail:
                    raise cb.BackupError('provider failed', 500)
                return tree
            def list_folder(self, parent):
                return [{'id': 11, 'name': 'a.txt', 'parent': parent, 'key': 'object', 'size': 3}]
        return Client()

    def test_prime_failure_degrades_but_does_not_raise(self):
        layout = CloudLayout(self.client(fail=True), 'root', cb.BackupError, str, lambda: None)
        self.assertFalse(layout.prime(99))
        self.assertTrue(layout.degraded)
        self.assertIn('provider failed', layout.last_error)
        self.assertIsNone(layout.file_map(99))
        # the per-folder path still works after a degraded prime
        self.assertEqual(layout.listing(99)['a.txt']['size'], 3)

    def test_file_map_walks_the_primed_cache_without_more_requests(self):
        tree = [
            {'id': 1, 'name': 'docs', 'parent': 99, 'key': None},
            {'id': 2, 'name': 'a.txt', 'parent': 1, 'key': 'object', 'size': 3},
            {'id': 3, 'name': 'b.txt', 'parent': 99, 'key': 'object', 'size': 4},
        ]
        layout = CloudLayout(self.client(tree), 'root', cb.BackupError, str, lambda: None)
        self.assertTrue(layout.prime(99))
        self.assertEqual(sorted(layout.file_map(99)), ['b.txt', 'docs/a.txt'])

    def test_file_map_rejects_cycles_instead_of_looping(self):
        tree = [
            {'id': 1, 'name': 'a', 'parent': 99, 'key': None},
            {'id': 99, 'name': 'root', 'parent': 1, 'key': None},
        ]
        layout = CloudLayout(self.client(tree), 'root', cb.BackupError, str, lambda: None)
        self.assertFalse(layout.prime(99))
        self.assertIsNone(layout.file_map(99))


class WalkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='.walk-test-')
        self.base = Path(self.temp.name)
        self.source = self.base / 'source'
        self.source.mkdir()
        self.engine = cb.BackupManager(self.base, FakeCloud())
        self.config = dict(self.engine.config, settleSeconds=0, exclude=[], maxFileMiB=0)

    def tearDown(self):
        self.temp.cleanup()

    def test_links_are_skipped_without_becoming_errors(self):
        (self.source / 'real').mkdir()
        (self.source / 'real' / 'a.txt').write_text('x')
        link = self.source / 'link'
        try:
            link.symlink_to(self.source / 'real', target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('this Windows session cannot create a link')
        errors, skips, links = [], [], []
        paths = list(self.engine.walk(self.source, self.config, errors, skips, links=links))
        self.assertEqual(errors, [])
        self.assertEqual(links, [str(link)])
        self.assertIn(self.source / 'real' / 'a.txt', paths)

    def test_recently_changed_files_are_deferred_instead_of_failed(self):
        fresh = self.source / 'fresh.txt'
        fresh.write_text('x')
        errors, skips, deferred = [], [], []
        paths = list(self.engine.walk(self.source, dict(self.config, settleSeconds=3600),
                                      errors, skips, deferred=deferred))
        self.assertEqual(errors, [])
        self.assertEqual(paths, [])
        self.assertEqual(deferred, [fresh])


class ChangedFileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='.changed-test-')
        self.base = Path(self.temp.name)
        self.source = self.base / 'source'
        self.source.mkdir()
        self.fake = FakeCloud()
        self.engine = cb.BackupManager(self.base, self.fake)
        config = self.engine.public()['config']
        config.update(syncBehavior='mirror', settleSeconds=0, folders=[{'path': str(self.source), 'name': 'Documents'}])
        self.engine.save_config(config)

    def tearDown(self):
        self.temp.cleanup()

    def test_a_file_that_changes_while_reading_is_deferred_not_failed(self):
        (self.source / 'busy.txt').write_text('x')
        with patch.object(self.engine, 'snapshot', side_effect=cb.FileChanged(self.source / 'busy.txt')), \
                patch.object(cb.time, 'sleep'):
            self.engine.sync()
        result = self.engine.state['lastResult']
        self.assertEqual(result['errors'], [])
        self.assertTrue(result['ok'])
        with self.engine.db() as db:
            statuses = dict(db.execute('SELECT status,count(*) FROM run_items WHERE run=? GROUP BY status',
                                       (result['id'],)))
        self.assertEqual(statuses, {'deferred': 1})


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='.capture-test-')
        self.base = Path(self.temp.name)
        self.source = self.base / 'source'
        self.source.mkdir()
        self.fake = FakeCloud()
        self.tree_calls = 0
        original = self.fake.list_folder
        def list_tree(parent, progress=None):
            self.tree_calls += 1
            return [dict(x) for x in self.fake.objects.values() if x['parent'] != 0 or True]
        self.fake.list_tree = list_tree
        self.engine = cb.BackupManager(self.base, self.fake)
        config = self.engine.public()['config']
        config.update(syncBehavior='mirror', settleSeconds=0, folders=[{'path': str(self.source), 'name': 'Documents'}])
        self.engine.save_config(config)

    def tearDown(self):
        self.temp.cleanup()

    def test_one_listing_pass_is_enough_and_the_folder_completes(self):
        (self.source / 'a.txt').write_text('a')
        (self.source / 'b.txt').write_text('bb')
        self.engine.sync()
        self.assertEqual(self.tree_calls, 1)
        summary = self.engine.public()['folderStats'][self.engine.config['folders'][0]['id']]
        self.assertTrue(summary['complete'])
        self.assertEqual(summary['issues'], 0)

    def test_deferred_files_keep_the_folder_incomplete(self):
        (self.source / 'a.txt').write_text('a')
        with patch.object(self.engine, 'snapshot', side_effect=cb.FileChanged(self.source / 'a.txt')), \
                patch.object(cb.time, 'sleep'):
            self.engine.sync()
        summary = self.engine.public()['folderStats'][self.engine.config['folders'][0]['id']]
        self.assertFalse(summary['complete'])
        self.assertEqual(summary['issues'], 0)


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='.history-test-')
        self.base = Path(self.temp.name)
        self.engine = cb.BackupManager(self.base, FakeCloud())

    def tearDown(self):
        self.temp.cleanup()

    def run_result(self, number):
        return {'id': ('%032x' % number), 'at': cb.now(), 'preview': False, 'uploaded': 0, 'unchanged': 0,
                'bytes': 0, 'files': 0, 'errors': ['خطای %d %s' % (index, 'x' * 400) for index in range(300)],
                'excluded': 0, 'samples': [{'path': 'p', 'bytes': 1, 'changed': False}] * 100,
                'manifests': [], 'completedJobs': [], 'trigger': 'daily', 'jobs': [], 'retry': False,
                'partial': False}

    def test_history_keeps_a_compact_trail(self):
        for number in range(4):
            self.engine.finish_result(self.run_result(number + 1))
        payload = json.dumps(self.engine.public(), ensure_ascii=False)
        self.assertLess(len(payload), 60000)
        newest = self.engine.history[0]
        self.assertEqual(newest['errorCount'], 300)
        self.assertLessEqual(len(newest['errors']), 10)
        self.assertTrue(all(len(text) <= 320 for text in newest['errors']))

    def test_only_recent_runs_keep_per_file_rows(self):
        with self.engine.db() as db:
            for number in range(6):
                db.execute('INSERT INTO run_items VALUES (?,?,?,?,?,?)',
                           ('%032x' % (number + 1), 'C:/old-%d' % number, 'ok', 1, '', None))
        for number in range(4):
            result = self.run_result(number + 1)
            with self.engine.db() as db:
                db.execute('INSERT INTO run_items VALUES (?,?,?,?,?,?)',
                           (result['id'], 'C:/run-%d' % number, 'ok', 1, '', None))
            self.engine.finish_result(result)
        with self.engine.db() as db:
            kept = {row[0] for row in db.execute('SELECT DISTINCT run FROM run_items')}
        self.assertEqual(len(kept), 3)


class PanelPayloadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='.payload-test-')
        self.base = Path(self.temp.name)
        self.engine = cb.BackupManager(self.base, FakeCloud())

    def tearDown(self):
        self.temp.cleanup()

    def test_public_payload_reports_client_and_server_diagnostics(self):
        payload = self.engine.public()
        self.assertIn('diagnostics', payload)
        self.assertIn('lastError', payload['diagnostics'])


class ServerErrorTests(unittest.TestCase):
    def test_unexpected_failures_leave_a_sanitized_note(self):
        temp = tempfile.TemporaryDirectory(prefix='.server-test-')
        self.addCleanup(temp.cleanup)
        manager = cb.BackupManager(Path(temp.name), FakeCloud())
        manager.note_panel_error(RuntimeError('D:\\private\\secret\\path'))
        note = manager.public()['diagnostics']['lastError']
        self.assertEqual(note['type'], 'RuntimeError')
        self.assertNotIn('secret', json.dumps(note, ensure_ascii=False))
        self.assertIn('عملیات', note['message'])


if __name__ == '__main__':
    unittest.main()
