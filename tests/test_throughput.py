"""Cloud hiccups must cost minutes, never a whole nightly window."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from hamrahi_backup import engine as cb
from test_engine import FakeCloud


class FlakyCloud(FakeCloud):
    """Fails a fixed number of calls before behaving like the real service."""

    def __init__(self):
        super().__init__()
        self.upload_failures = 0
        self.tree_failures = 0
        self.status = 502
        self.upload_attempts = 0
        self.tree_calls = 0

    def upload(self, path, name, parent, progress=lambda x: None, **kwargs):
        self.upload_attempts += 1
        if self.upload_failures:
            self.upload_failures -= 1
            raise cb.BackupError('synthetic outage', self.status)
        return super().upload(path, name, parent, progress, **kwargs)

    def list_tree(self, parent, progress=None):
        self.tree_calls += 1
        if self.tree_failures:
            self.tree_failures -= 1
            raise cb.BackupError('synthetic listing outage', self.status)
        items, pending = [], [parent]
        while pending:
            owner = pending.pop()
            for item in list(self.objects.values()):
                if item['parent'] == owner:
                    items.append(dict(item))
                    if not item.get('key'):
                        pending.append(item['id'])
        return items


class SyncHarness(unittest.TestCase):
    """Temporary folder, fake provider and a manager wired to it."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.source = self.base / 'source'
        self.source.mkdir()
        self.cloud = FlakyCloud()
        self.manager = cb.BackupManager(self.base, self.cloud)
        self.manager.save_config(self.manager.config | {'settleSeconds': 0, 'verifyUploads': False,
            'folders': [{'path': str(self.source), 'name': 'Source'}]})
        self.pause = patch.object(cb, 'OUTAGE_PAUSE_SECONDS', (0, 0, 0, 0))
        self.pause.start()

    def tearDown(self):
        self.pause.stop()
        self.manager.close()
        self.temp.cleanup()

    def publish(self, count=3):
        for number in range(count):
            (self.source / f'file-{number}.txt').write_text('payload ' + str(number), encoding='utf-8')

    def files(self):
        return [item for item in self.cloud.objects.values() if item.get('key')]

    def statuses(self):
        run = self.manager.state['lastResult']['id']
        with closing(sqlite3.connect(self.manager.state_dir / 'index.sqlite3')) as db:
            return dict(db.execute('SELECT status,count(*) FROM run_items WHERE run=? GROUP BY status', (run,)))


class ThroughputTests(SyncHarness):

    def test_zero_byte_allocation_failure_does_not_block_retry_of_real_content(self):
        self.manager.save_config(self.manager.config | {'uploadWorkers': 1})
        self.manager.state['trigger'] = 'daily'
        self.publish(2)
        for number in range(60):
            (self.source / f'blank-{number}').touch()
        calls = []
        upload = self.cloud.upload

        def outage(path, name, parent, **kwargs):
            calls.append(name)
            if name.startswith('blank-'):
                raise cb.EmptyUploadUnavailable('zero bytes unavailable', 502)
            if calls.count(name) == 1:
                raise cb.BackupError('first attempt interrupted', 502)
            return upload(path, name, parent, **kwargs)

        with patch.object(self.cloud, 'upload', side_effect=outage):
            self.manager.sync()
        result = self.manager.state['lastResult']
        self.assertFalse(result['ok'])
        self.assertEqual(result['completedJobs'], [])
        self.assertEqual(self.statuses(), {'ok': 2, 'deferred': 60})
        self.assertEqual(sum(name.startswith('blank-') for name in calls), 3)
        self.assertTrue(any('صفر بایتی' in text for text in result['warnings']))
        self.manager.sync()
        self.assertTrue(self.manager.state['lastResult']['ok'])
        self.assertEqual(self.statuses(), {'unchanged': 2, 'ok': 60})
        self.assertEqual(len(self.files()), 62)

    def test_deferral_does_not_cross_folder_boundaries_or_expand_sql_wildcards(self):
        root = self.base / 'نمونه_%'
        sibling = self.base / 'نمونه_%_other'
        unrelated = self.base / 'نمونهABC'
        for folder in (root, sibling, unrelated):
            self.manager.record_item('current', folder / 'file', 'queued', 0)
        self.manager.record_item('current', root / 'done', 'ok', 0)
        self.manager.record_item('earlier', root / 'file', 'queued', 0)
        self.assertEqual(self.manager.settle_pending('current', root, 'retry', 'empty'), 1)
        with self.manager.db() as database:
            rows = database.execute('SELECT path,status,error FROM run_items WHERE run=?', ('current',)).fetchall()
        self.assertIn((str(root / 'file'), 'deferred', 'empty'), rows)
        self.assertEqual(sum(row[1] == 'queued' for row in rows), 2)

    def test_independent_existing_downloads_overlap_and_both_are_checked(self):
        self.publish(2)
        self.manager.sync()
        self.manager.save_config(self.manager.config | {'uploadWorkers': 2, 'verifyUploads': True})
        ready = threading.Barrier(2, timeout=5)
        verify = self.cloud.verify

        def verify_together(*args, **kwargs):
            ready.wait()
            return verify(*args, **kwargs)

        with patch.object(self.cloud, 'verify', side_effect=verify_together):
            self.manager.sync()
        self.assertTrue(self.manager.state['lastResult']['ok'])
        self.assertEqual(self.cloud.verifications, 2)
        self.assertEqual(self.cloud.uploads, 2)

    def test_fallback_reads_independent_destinations_in_parallel(self):
        self.manager.save_config(self.manager.config | {'uploadWorkers': 2})
        for folder in ('first', 'second'):
            target = self.source / folder
            target.mkdir()
            (target / 'item').write_bytes(b'original')
        self.manager.sync()
        owners = {item['parent'] for item in self.files()}
        for folder in ('first', 'second'):
            (self.source / folder / 'new').write_bytes(b'new content')
        self.cloud.tree_failures = 99
        self.manager.state['trigger'] = 'daily'
        ready = threading.Barrier(2, timeout=5)
        guard = threading.Lock()
        listing = self.cloud.list_folder

        def list_together(owner=None):
            with guard:
                first_visit = owner in owners
                owners.discard(owner)
            if first_visit:
                ready.wait()
            return listing(owner)

        with patch.object(self.cloud, 'list_folder', side_effect=list_together):
            self.manager.sync()
        self.assertFalse(owners)
        self.assertEqual(self.statuses(), {'ok': 2, 'unchanged': 2})
        self.assertEqual(len(self.files()), 4)

    def test_empty_upload_outage_cannot_starve_missing_indexed_files(self):
        self.publish(3)
        self.manager.sync()
        del self.cloud.objects[self.files()[0]['id']]
        self.manager.save_config(self.manager.config | {'uploadWorkers': 1})
        self.manager.state['trigger'] = 'daily'
        self.cloud.tree_failures = 99
        for number in range(20):
            (self.source / f'empty-{number}').touch()
        original_upload = self.cloud.upload

        def reject_empty(path, *args, **kwargs):
            if not path.stat().st_size:
                raise cb.BackupError('empty object unavailable', 503)
            return original_upload(path, *args, **kwargs)

        with patch.object(self.cloud, 'upload', side_effect=reject_empty), patch.object(cb, 'OUTAGE_MAX_PAUSES', 1):
            self.manager.sync()
        statuses = self.statuses()
        self.assertEqual(statuses['unchanged'], 2)
        self.assertEqual(statuses['ok'], 1)
        self.assertEqual(statuses.get('error', 0) + statuses.get('deferred', 0), 20)
        self.assertFalse(self.manager.state['lastResult']['ok'])
        self.manager.sync()
        self.assertEqual(self.statuses(), {'ok': 20, 'unchanged': 3})
        self.assertEqual(len(self.files()), 23)

    def test_one_transient_error_never_ends_the_run_as_failed(self):
        self.publish()
        self.cloud.upload_failures = 1
        self.manager.sync()
        result = self.manager.state['lastResult']
        self.assertTrue(result['ok'], result['errors'])
        self.assertEqual(result['uploaded'], 3)
        self.assertEqual(result['errorCount'], 0)
        self.assertEqual(len(self.files()), 3)

    def test_short_outage_is_absorbed_by_retrying_the_same_file(self):
        self.publish(4)
        self.cloud.upload_failures = 6
        self.manager.sync()
        result = self.manager.state['lastResult']
        self.assertTrue(result['ok'], result['errors'])
        self.assertEqual(result['uploaded'], 4)
        self.assertEqual(len(self.files()), 4)

    def test_retries_are_bounded_and_reported_once(self):
        self.publish(2)
        self.cloud.upload_failures = 1000
        self.manager.sync()
        result = self.manager.state['lastResult']
        self.assertFalse(result['ok'])
        self.assertEqual(result['errorCount'], 2)
        self.assertEqual(self.cloud.upload_attempts, 2 * (cb.TRANSIENT_RETRIES + 1))
        self.assertEqual(self.files(), [])

    def test_stopped_batch_never_leaves_files_queued_forever(self):
        self.publish(12)
        self.cloud.upload_failures = 10000
        with patch.object(cb, 'OUTAGE_MAX_PAUSES', 1):
            self.manager.sync()
        statuses = self.statuses()
        self.assertNotIn('queued', statuses)
        self.assertNotIn('processing', statuses)
        self.assertGreater(statuses.get('deferred', 0) + statuses.get('error', 0), 0)
        self.cloud.upload_failures = 0
        self.manager.sync()
        self.assertTrue(self.manager.state['lastResult']['ok'])
        self.assertEqual(self.manager.state['lastResult']['uploaded'], 12)

    def test_recovered_batches_can_survive_several_separate_outages(self):
        self.publish(40)
        self.manager.save_config(self.manager.config | {'uploadWorkers': 1})
        upload = self.cloud.upload
        attempts = 0

        def intermittent(path, name, parent, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts in range(1, 9) or attempts in range(19, 27) or attempts in range(37, 45):
                raise cb.BackupError('synthetic outage', 502)
            return upload(path, name, parent, **kwargs)

        with patch.object(cb, 'OUTAGE_MAX_PAUSES', 1), patch.object(self.cloud, 'upload', side_effect=intermittent):
            self.manager.sync()
        result = self.manager.state['lastResult']
        self.assertTrue(result['ok'], result['errors'])
        self.assertEqual(self.statuses(), {'ok': 40})
        self.assertEqual(len(self.files()), 40)

    def test_listing_failure_is_retried_before_degrading(self):
        self.publish()
        self.cloud.tree_failures = 2
        self.manager.sync()
        result = self.manager.state['lastResult']
        self.assertTrue(result['ok'], result['errors'])
        self.assertFalse([item for item in result.get('warnings', []) if 'فهرست یکجای ابر' in str(item)])
        self.assertEqual(self.cloud.tree_calls, 3)

    def test_exhausted_late_page_does_not_restart_large_inventory(self):
        self.publish(3)
        self.manager.sync()
        missing = self.files()[0]
        del self.cloud.objects[missing['id']]
        self.manager.state['trigger'] = 'daily'

        def failed_page(owner, progress):
            progress(121, 230)
            raise cb.BackupError('page retries exhausted', 502)

        with patch.object(self.cloud, 'list_tree', side_effect=failed_page) as listing:
            self.manager.sync()
        self.assertEqual(listing.call_count, 1)
        self.assertEqual(self.statuses(), {'ok': 1, 'unchanged': 2})
        self.assertTrue(self.manager.state['lastResult']['ok'])
        self.assertEqual(len(self.files()), 3)

    def test_unconfirmed_writes_share_one_fresh_listing_per_directory(self):
        self.publish(7)
        self.manager.save_config(self.manager.config | {'uploadWorkers': 1})
        upload, listing = self.cloud.upload, self.cloud.list_folder
        reads_after_batch = []
        def lost_response(*args, **kwargs):
            upload(*args, **kwargs)
            raise cb.BackupError('lost completion response', 502)
        def count_reads(parent=None):
            if self.cloud.uploads == 7:
                reads_after_batch.append(parent)
            return listing(parent)
        with patch.object(self.cloud, 'upload', side_effect=lost_response), \
                patch.object(self.cloud, 'list_folder', side_effect=count_reads):
            self.manager.sync()
        self.assertTrue(self.manager.state['lastResult']['ok'])
        self.assertEqual(len(reads_after_batch), 1)
        self.assertEqual(self.cloud.uploads, 7)
        self.assertEqual(self.cloud.verifications, 7)

    def test_one_failing_directory_does_not_starve_healthy_siblings(self):
        self.manager.save_config(self.manager.config | {'uploadWorkers': 1})
        broken = self.source / 'broken'
        broken.mkdir()
        for number in range(30):
            (broken / f'{number}.txt').write_bytes(b'12345')
        (self.source / 'fresh.txt').write_bytes(b'new')
        upload = self.cloud.upload
        def partial_outage(path, name, parent, **kwargs):
            if name != 'fresh.txt':
                raise cb.BackupError('rejected by one destination', 502)
            return upload(path, name, parent, **kwargs)
        self.manager.state['trigger'] = 'daily'
        with patch.object(cb, 'OUTAGE_MAX_PAUSES', 1), patch.object(self.cloud, 'upload', side_effect=partial_outage):
            self.manager.sync()
        result = self.manager.state['lastResult']
        self.assertFalse(result['ok'])
        self.assertEqual([item['name'] for item in self.files()], ['fresh.txt'])
        self.assertEqual(sum(self.statuses().values()), 31)
        self.assertGreater(self.statuses().get('deferred', 0), 0)
        self.assertEqual(self.manager.items({'run': result['id'], 'filter': 'error'})['total'],
                         self.statuses().get('error', 0))
        self.assertEqual(self.manager.items({'run': result['id'], 'filter': 'deferred'})['total'],
                         self.statuses()['deferred'])

    def test_empty_cloud_listing_is_not_treated_as_success_after_failures(self):
        self.publish(1)
        self.cloud.tree_failures = 99
        self.manager.sync()
        result = self.manager.state['lastResult']
        self.assertTrue(result.get('warnings'))
        self.assertEqual(result['uploaded'], 1)

    def test_already_matching_files_are_settled_without_a_second_listing(self):
        self.publish(5)
        self.manager.sync()
        self.assertEqual(self.manager.state['lastResult']['uploaded'], 5)
        uploads = self.cloud.uploads
        listings = []
        original = self.cloud.list_folder

        def counting(parent=None, progress=None):
            listings.append(parent)
            return original(parent)

        self.cloud.list_folder = counting
        self.manager.state['trigger'] = 'daily'
        self.manager.sync()
        result = self.manager.state['lastResult']
        self.assertTrue(result['ok'], result['errors'])
        self.assertEqual(result['uploaded'], 0)
        self.assertEqual(result['deferred'], 0)
        self.assertEqual(result['unchanged'], 5)
        self.assertEqual(self.cloud.uploads, uploads)
        # Only the root and job folder are resolved; nothing scales with files.
        self.assertLessEqual(len(listings), 4)
        self.assertEqual(self.statuses().get('unchanged'), 5)
        self.assertNotIn('deferred', self.statuses())

    def test_daily_fallback_prioritizes_small_new_file_and_still_checks_old_files(self):
        old = self.source / 'old.txt'
        old.write_bytes(b'old content' * 20)
        self.manager.sync()
        prior = self.files()[0]
        del self.cloud.objects[prior['id']]
        (self.source / 'new.txt').write_bytes(b'new')
        self.manager.save_config(self.manager.config | {'uploadWorkers': 1})
        self.manager.state['trigger'] = 'daily'
        self.cloud.tree_failures = 99
        with patch.object(self.cloud, 'upload', wraps=self.cloud.upload) as upload:
            self.manager.sync()
        self.assertEqual([call.args[1] for call in upload.call_args_list], ['new.txt', 'old.txt'])
        self.assertEqual(self.manager.state['lastResult']['uploaded'], 2)
        self.assertEqual(self.manager.state['lastResult']['completedJobs'],
                         self.manager.state['lastResult']['jobs'])
        self.assertTrue(self.manager.state['lastResult']['ok'])


class MirrorReplacementTests(SyncHarness):
    """A drifted cloud copy of the same name is replaced, never failed forever."""

    def cloud_file(self, name):
        return next(item for item in self.cloud.objects.values() if item['name'] == name)

    def test_duplicate_cloud_name_only_blocks_the_affected_file(self):
        for use_bulk_listing in (True, False):
            with self.subTest(bulk=use_bulk_listing):
                self.cloud.objects.clear()
                self.cloud.tree_failures = 0 if use_bulk_listing else 99
                self.publish(3)
                self.manager.sync()
                original = self.cloud_file('file-0.txt')
                duplicate_id = self.cloud.next_id
                self.cloud.next_id += 1
                self.cloud.objects[duplicate_id] = dict(original, id=duplicate_id, data=b'remote edit')
                (self.source / 'file-0.txt').write_bytes(b'cannot replace an ambiguous object')
                (self.source / 'file-1.txt').write_bytes(b'new local content')
                (self.source / 'file-2.txt').unlink()
                self.manager.state['trigger'] = 'daily'
                self.manager.sync()
                self.assertEqual(self.cloud_file('file-1.txt')['data'], b'new local content')
                self.assertIn(duplicate_id, self.cloud.objects)
                self.assertEqual(self.cloud.objects[original['id']], original)
                self.assertTrue(self.cloud_file('file-2.txt'))
                self.assertFalse(self.manager.state['lastResult']['ok'])
                self.assertEqual(self.manager.state['lastResult']['errorCount'], 1)

    def test_changed_file_replaces_the_same_name_object(self):
        (self.source / 'report.txt').write_text('first', encoding='utf-8')
        self.manager.sync()
        original = self.cloud_file('report.txt')['id']
        (self.source / 'report.txt').write_text('second version', encoding='utf-8')
        self.manager.state['trigger'] = 'daily'
        self.manager.sync()
        result = self.manager.state['lastResult']
        self.assertTrue(result['ok'], result['errors'])
        self.assertEqual(result['uploaded'], 1)
        copies = [item for item in self.cloud.objects.values() if item['name'] == 'report.txt']
        self.assertEqual(len(copies), 1)
        self.assertEqual(copies[0]['data'], b'second version')
        self.assertIn(original, self.cloud.native_versions)
        self.assertEqual(result['deferred'], 0)

    def test_cloud_only_size_drift_is_repaired(self):
        (self.source / 'report.txt').write_text('payload', encoding='utf-8')
        self.manager.sync()
        self.cloud_file('report.txt')['size'] = 999999
        self.manager.state['trigger'] = 'daily'
        self.manager.sync()
        result = self.manager.state['lastResult']
        self.assertTrue(result['ok'], result['errors'])
        self.assertEqual(result['errorCount'], 0)
        copies = [item for item in self.cloud.objects.values() if item['name'] == 'report.txt']
        self.assertEqual(len(copies), 1)
        self.assertEqual(copies[0]['size'], 7)
        self.assertEqual(copies[0]['data'], b'payload')


class StartUploadRetryTests(unittest.TestCase):
    def setUp(self):
        self.client = cb.HamrahiClient(Path(tempfile.mkdtemp()))

    def test_transient_5xx_on_start_upload_is_safely_repeated(self):
        calls = []
        payload = {'signed_urls': ['https://x'], 'chunk_size': 1, 'key': 'k', 'upload_id': 'u'}

        def fake(method, path, data, auth, retry, **kwargs):
            calls.append(path)
            if len(calls) < 3:
                raise cb.BackupError('synthetic outage', 502)
            return payload

        with patch.object(self.client, '_json_once', side_effect=fake), patch.object(cb.time, 'sleep'):
            self.assertEqual(self.client.start_upload(10), payload)
        self.assertEqual(len(calls), 3)

    def test_permanent_start_upload_error_is_not_repeated(self):
        calls = []

        def fake(method, path, data, auth, retry, **kwargs):
            calls.append(path)
            raise cb.BackupError('rejected', 400)

        with patch.object(self.client, '_json_once', side_effect=fake), patch.object(cb.time, 'sleep'):
            with self.assertRaises(cb.BackupError):
                self.client.start_upload(10)
        self.assertEqual(len(calls), 1)
