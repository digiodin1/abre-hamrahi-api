import gzip
import json
from pathlib import Path
import tempfile
import unittest

from hamrahi_backup.engine import BackupError, BackupManager
from hamrahi_backup.profile import load_profile
from hamrahi_backup.recovery import export_profile, restore_profile
from test_engine import FakeCloud


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        base = Path(workspace.name)
        self.home = base / 'new-user'
        self.source = base / 'پوشه'
        self.source.mkdir()
        self.cloud = FakeCloud()
        original = BackupManager(base, self.cloud, state_dir=self.source / 'private' / '.backup')
        self.addCleanup(original.close)
        self.kit = original.state_dir / 'restore'
        original.save_config(original.config | {
            'verifyUploads': False, 'settleSeconds': 0, 'automatic': True,
            'remoteRoot': 'Previous host', 'exclude': [],
            'folders': [{'path': str(self.source), 'syncMode': 'daily',
                         'dailyTime': '22:30', 'dailyEndTime': '05:00'}]})
        (self.source / 'a.txt').write_bytes(b'private-content')
        (self.source / 'b.txt').write_bytes(b'other')
        original.sync()
        (original.state_dir / 'session.bin').write_bytes(b'private-session')
        self.assertEqual(export_profile(original.state_dir, 8799, self.kit), 2)

    def recover(self):
        directory, port = restore_profile(self.home, self.kit)
        self.assertEqual(load_profile(self.home), (directory, port))
        self.assertEqual(port, 8799)
        manager = BackupManager(directory, self.cloud, state_dir=directory, port=port)
        self.addCleanup(manager.close)
        return manager

    def test_recovery_preserves_schedule_but_needs_fresh_login_and_confirmation(self):
        self.assertEqual({path.name for path in self.kit.iterdir()}, {'index.jsonl.gz', 'recovery.json'})
        content = gzip.decompress((self.kit / 'index.jsonl.gz').read_bytes()) + (self.kit / 'recovery.json').read_bytes()
        for private in (b'private-session', b'private-content', b'test-access'):
            self.assertNotIn(private, content)
        manager = self.recover()
        self.assertFalse((manager.state_dir / 'session.bin').exists())
        self.assertTrue(manager.config['automaticPaused'])
        self.assertFalse(manager.config['startupEnabled'])
        self.assertEqual(manager.config['remoteRoot'], 'Previous host')
        folder = manager.config['folders'][0]
        self.assertEqual((folder['syncMode'], folder['dailyTime'], folder['dailyEndTime']),
                         ('daily', '22:30', '05:00'))
        manager.save_config(manager.config | {'recoveryPending': False, 'automaticPaused': False})
        self.assertTrue(manager.config['automaticPaused'])
        with self.assertRaises(BackupError):
            manager.start('sync')
        with self.assertRaises(BackupError):
            manager.handle('resume', {})
        self.cloud.tokens = {}
        with self.assertRaises(BackupError):
            manager.handle('resume', {'confirmRecovery': True})
        self.assertTrue(manager.config['recoveryPending'])

    def test_missing_cloud_only_files_are_preserved_but_later_local_deletions_work(self):
        manager = self.recover()
        (self.source / 'b.txt').unlink()
        manager.handle('resume', {'confirmRecovery': True})
        manager.sync()
        self.assertEqual(self.cloud.uploads, 2)
        self.assertFalse(self.cloud.trashed)
        self.assertTrue(manager.state['lastResult']['warnings'])
        (self.source / 'a.txt').unlink()
        manager.sync()
        self.assertEqual([item['name'] for item in self.cloud.trashed.values()], ['a.txt'])
        self.assertTrue(any(item['name'] == 'b.txt' for item in self.cloud.objects.values()))

    def test_missing_or_empty_folders_cannot_resume(self):
        manager = self.recover()
        replacement = self.source.parent / 'replacement'
        for exists in (False, True):
            if exists:
                replacement.mkdir()
            manager.save_config(manager.config | {'folders': [{'path': str(replacement)}]})
            with self.assertRaises(BackupError):
                manager.handle('resume', {'confirmRecovery': True})
        self.assertFalse(self.cloud.trashed)

    def test_broken_kit_never_activates_or_replaces_an_existing_profile(self):
        archive = self.kit / 'index.jsonl.gz'
        payload = archive.read_bytes()
        archive.write_bytes(payload[:-8])
        with self.assertRaises(ValueError):
            restore_profile(self.home, self.kit)
        self.assertFalse((self.home / 'launcher.json').exists())
        archive.write_bytes(payload)
        manager = self.recover()
        with self.assertRaises(BackupError):
            restore_profile(self.home, self.kit)
        self.assertEqual(load_profile(self.home)[0], manager.state_dir)
        self.assertTrue(json.loads(manager.config_path.read_text('utf-8'))['recoveryPending'])
