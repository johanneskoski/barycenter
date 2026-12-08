import datetime
import glob
import json
import os
import stat
import time
import unittest

from bary import buffer
from tests.helpers import TempState, assistant, text, user, write_jsonl


def iso(seconds_ago):
    return datetime.datetime.fromtimestamp(time.time() - seconds_ago, datetime.timezone.utc).isoformat()


class Buffer(unittest.TestCase):
    def setUp(self):
        self.t = TempState()
        self.transcript = self.t.path('transcript.jsonl')
        write_jsonl(self.transcript, [
            user('Hello from the human', iso(120), 'u1'),
            assistant([text('Hello back')], iso(60), 'a1'),
        ])
        self.data = {'transcript_path': self.transcript, 'session_id': 'abc', 'hook_event_name': 'Stop'}

    def tearDown(self):
        self.t.cleanup()

    def day_lines(self):
        rows = []
        for p in sorted(glob.glob(os.path.join(self.t.cfg['state_dir'], 'buffer', 'abc', '*.jsonl'))):
            with open(p, encoding='utf-8') as f:
                rows += [json.loads(r) for r in f if r.strip()]
        return rows

    def test_copies_lines_once(self):
        buffer.run(self.data, self.t.cfg)
        buffer.run(self.data, self.t.cfg)
        self.assertEqual([r.get('uuid') for r in self.day_lines()], ['u1', 'a1'])

    def test_files_are_private(self):
        buffer.run(self.data, self.t.cfg)
        path = glob.glob(os.path.join(self.t.cfg['state_dir'], 'buffer', 'abc', '*.jsonl'))[0]
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        folder = os.path.join(self.t.cfg['state_dir'], 'buffer')
        self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)

    def test_precompact_adds_marker(self):
        buffer.run(dict(self.data, hook_event_name='PreCompact', trigger='auto'), self.t.cfg)
        markers = [r for r in self.day_lines() if r.get('barycenter') == 'PreCompact']
        self.assertEqual(len(markers), 1)
        self.assertEqual(markers[0]['trigger'], 'auto')

    def test_last_human_is_recorded(self):
        buffer.run(self.data, self.t.cfg)
        with open(os.path.join(self.t.cfg['state_dir'], 'last_human.txt'), encoding='utf-8') as f:
            stamp = datetime.datetime.fromisoformat(f.read().strip())
        self.assertLess(abs(stamp.timestamp() - (time.time() - 120)), 5)

    def test_old_lines_and_files_expire(self):
        write_jsonl(self.transcript, [user('Very old words', iso(200 * 3600), 'old'),
                                      user('New words', iso(10), 'new')])
        buffer.run(self.data, self.t.cfg)
        self.assertEqual([r['uuid'] for r in self.day_lines()], ['new'])
        old_file = os.path.join(self.t.cfg['state_dir'], 'buffer', 'abc', '2000-01-01.jsonl')
        with open(old_file, 'w') as f:
            f.write('{}\n')
        past = time.time() - 200 * 3600
        os.utime(old_file, (past, past))
        buffer.run(self.data, self.t.cfg)
        self.assertFalse(os.path.exists(old_file))

    def test_everything_in_the_state_folder_is_private(self):
        buffer.run(dict(self.data, hook_event_name='PreCompact'), self.t.cfg)
        from bary import config
        config.log_error(self.t.cfg, 'test', 'an error')
        for root, dirs, files in os.walk(self.t.cfg['state_dir']):
            for d in dirs:
                self.assertEqual(stat.S_IMODE(os.stat(os.path.join(root, d)).st_mode), 0o700, d)
            for name in files:
                self.assertEqual(stat.S_IMODE(os.stat(os.path.join(root, name)).st_mode), 0o600, name)

    def test_session_names_are_safe(self):
        self.assertEqual(buffer.session_name('3f1c0a2e-6d1b-4d7e-9a77-1c2b3d4e5f60'),
                         '3f1c0a2e-6d1b-4d7e-9a77-1c2b3d4e5f60')
        for bad in ('..', '.', '../x', 'a/b', '', None, 'x' * 65):
            self.assertEqual(buffer.session_name(bad), 'unknown')

    def test_missing_transcript_is_quiet(self):
        buffer.run({'transcript_path': self.t.path('nope.jsonl')}, self.t.cfg)
        self.assertFalse(os.path.exists(os.path.join(self.t.cfg['state_dir'], 'buffer')))


if __name__ == '__main__':
    unittest.main()
