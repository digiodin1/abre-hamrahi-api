from types import SimpleNamespace
import unittest

from hamrahi_backup.audit import match_summary


def manager_with(*folders):
    return SimpleNamespace(config={'folders': list(folders)})


STAMP = '2026-11-12'


class VolumeRatioTests(unittest.TestCase):
    def test_only_enabled_folder_totals_determine_percentage(self):
        manager = manager_with({'id': 'a', 'enabled': True}, {'id': 'b', 'enabled': True},
                               {'id': 'off', 'enabled': False})
        summaries = {'a': {'localBytes': 100, 'cloudBytes': 40, 'localFiles': 10, 'cloudFiles': 4,
                           'checkedAt': STAMP, 'stale': True, 'complete': False},
                     'b': {'localBytes': 300, 'cloudBytes': 60, 'localFiles': 30, 'cloudFiles': 6,
                           'checkedAt': STAMP, 'stale': False, 'complete': True}}
        result = match_summary(manager, summaries)
        self.assertEqual(result['percent'], 25)
        self.assertEqual(result['totalBytes'], 400)
        self.assertEqual(result['cloudBytes'], 100)
        self.assertFalse(result['complete'])
        summaries['a'].update(cloudBytes=340, cloudFiles=34)
        result = match_summary(manager, summaries)
        self.assertEqual(result['percent'], 100)
        self.assertTrue(result['complete'])
        summaries['a'].update(cloudBytes=440, cloudFiles=44)
        result = match_summary(manager, summaries)
        self.assertAlmostEqual(result['percent'], 80)
        self.assertEqual(result['extraBytes'], 100)
        self.assertFalse(result['complete'])

    def test_missing_observation_and_empty_folders(self):
        manager = manager_with({'id': 'a', 'enabled': True})
        self.assertIsNone(match_summary(manager, {})['percent'])
        result = match_summary(manager, {'a': {'localBytes': 0, 'cloudBytes': 0, 'localFiles': 0,
                                               'cloudFiles': 0, 'checkedAt': STAMP}})
        self.assertEqual(result['percent'], 100)

    def test_changed_scope_or_unreadable_source_never_claims_known_percentage(self):
        manager = manager_with({'id': 'a', 'enabled': True})
        for flag in ('scopeChanged', 'sizeUnreadable'):
            result = match_summary(manager, {'a': {'localBytes': 100, 'cloudBytes': 100, 'localFiles': 5,
                                                    'cloudFiles': 5, 'checkedAt': '2026-11-14', flag: True}})
            self.assertIsNone(result['percent'])
            self.assertFalse(result['known'])
            self.assertFalse(result['complete'])

    def test_percentage_follows_bytes_that_must_be_synced(self):
        manager = manager_with({'id': 'a', 'enabled': True})
        result = match_summary(manager, {'a': {'localTotalBytes': 7057009493, 'localBytes': 65102881,
                                               'cloudBytes': 65129830, 'localFiles': 12000, 'cloudFiles': 12000,
                                               'checkedAt': STAMP}})
        self.assertEqual(result['totalBytes'], 65102881)
        self.assertEqual(result['excludedBytes'], 7057009493 - 65102881)
        self.assertAlmostEqual(result['percent'], 100 * 65102881 / 65129830, places=6)
        self.assertLess(result['percent'], 100)
        self.assertGreater(result['percent'], 99.9)
        self.assertEqual(result['scope'], 'eligible-files')

    def test_one_missing_small_file_still_lowers_the_match(self):
        manager = manager_with({'id': 'a', 'enabled': True})
        result = match_summary(manager, {'a': {'localBytes': 1000000, 'cloudBytes': 1000000,
                                               'localFiles': 1000, 'cloudFiles': 999, 'checkedAt': STAMP}})
        self.assertEqual(result['bytePercent'], 100)
        self.assertAlmostEqual(result['filePercent'], 99.9)
        self.assertAlmostEqual(result['percent'], 99.9)
        self.assertFalse(result['complete'])

    def test_excess_cloud_volume_reduces_similarity_instead_of_exceeding_100(self):
        manager = manager_with({'id': 'a', 'enabled': True})
        for local, cloud, expected in ((65085513, 65112462, 99.95861160955628),
                                       (0, 10, 0), (10, 0, 0), (100, 200, 50),
                                       (200, 100, 50), (100, 100, 100)):
            with self.subTest(local=local, cloud=cloud):
                result = match_summary(manager, {'a': {'localBytes': local, 'cloudBytes': cloud,
                                                       'localFiles': 1 if local else 0,
                                                       'cloudFiles': 1 if cloud else 0, 'checkedAt': STAMP}})
                self.assertAlmostEqual(result['percent'], expected, places=5)
                self.assertGreaterEqual(result['percent'], 0)
                self.assertLessEqual(result['percent'], 100)
