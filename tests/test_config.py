import datetime
import json
import os
import stat
import tempfile
import time
import unittest

from bary import config


class Config(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, 'config.json')

    def tearDown(self):
        self.dir.cleanup()

    def load(self, data):
        with open(self.path, 'w', encoding='utf-8') as f:
            f.write(data if isinstance(data, str) else json.dumps(data))
        return config.load(self.path)

    def test_missing_file_means_defaults_without_warnings(self):
        cfg = config.load(os.path.join(self.dir.name, 'nope.json'))
        self.assertEqual((cfg['timezone'], cfg['_warnings']), ('', []))

    def test_values_are_merged(self):
        cfg = self.load({'timezone': 'Europe/Helsinki', 'recall': {'max_files': 5}})
        self.assertEqual((cfg['timezone'], cfg['recall']['max_files'], cfg['recall']['extensions']),
                         ('Europe/Helsinki', 5, ['.md']))

    def test_unknown_timezone_is_reported(self):
        cfg = self.load({'timezone': 'Europe/Helsinky'})
        self.assertEqual(cfg['timezone'], '')
        self.assertIn('unknown timezone', cfg['_warnings'][0])

    def test_no_timezone_means_the_computers_own(self):
        saved = os.environ.get('TZ')
        try:
            os.environ['TZ'] = 'Europe/Helsinki'
            self.assertEqual(str(config.timezone({'timezone': ''})), 'Europe/Helsinki')
            os.environ.pop('TZ')
            time.tzset()
            now = datetime.datetime.now()
            self.assertEqual(now.replace(tzinfo=config.timezone({'timezone': ''})).utcoffset(),
                             now.astimezone().utcoffset())
        finally:
            if saved is None:
                os.environ.pop('TZ', None)
            else:
                os.environ['TZ'] = saved
            time.tzset()

    def test_wrong_types_keep_defaults(self):
        cfg = self.load({'state_dir': 5, 'recall': [], 'skip_prefixes': [1]})
        self.assertEqual(cfg['state_dir'], os.path.expanduser('~/.barycenter'))
        self.assertEqual(len(cfg['_warnings']), 3)

    def test_guard_settings_are_checked(self):
        cfg = self.load({'guards': {'delete': {'mode': 'maybe'}, 'time': {'log_patterns': ['diary/', '(']}}})
        self.assertEqual(cfg['guards']['delete']['mode'], 'ask')
        self.assertEqual(cfg['guards']['time']['log_patterns'], ['diary/'])
        self.assertEqual(len(cfg['_warnings']), 2)

    def test_broken_or_odd_files_mean_defaults(self):
        self.assertIn('could not read', self.load('{not json')['_warnings'][0])
        self.assertIn('not a JSON object', self.load([1, 2])['_warnings'][0])

    def test_logs_are_private_and_bounded(self):
        cfg = config.load(os.path.join(self.dir.name, 'nope.json'))
        cfg['state_dir'] = os.path.join(self.dir.name, 'state')
        config.log_error(cfg, 'test', 'something went wrong')
        log = os.path.join(cfg['state_dir'], 'errors.log')
        self.assertEqual(stat.S_IMODE(os.stat(log).st_mode), 0o600)
        with open(log, 'a') as f:
            f.write('x' * (config.LOG_LIMIT + 1))
        config.log_error(cfg, 'test', 'again')
        self.assertTrue(os.path.exists(log + '.1'))
        self.assertLess(os.path.getsize(log), 200)

    def test_settings_warning_is_logged_once(self):
        cfg = self.load({'timezone': 'Nowhere/Never'})
        cfg['state_dir'] = os.path.join(self.dir.name, 'state')
        config.warn_once(cfg, 'test')
        config.warn_once(cfg, 'test')
        with open(os.path.join(cfg['state_dir'], 'errors.log'), encoding='utf-8') as f:
            self.assertEqual(len(f.readlines()), 1)


if __name__ == '__main__':
    unittest.main()
