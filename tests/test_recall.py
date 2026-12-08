import datetime
import io
import json
import os
import unittest

from bary import recall
from tests.helpers import TempState

FILLER = [
    'We went for a walk and talked about the weather and the week ahead.',
    'Notes about breakfast, coffee and a quiet morning at home.',
    'A list of small chores: laundry, dishes, plants, groceries.',
    'Thoughts about a book we are reading together, chapter by chapter.',
    'The evening was calm. We watched the rain and said good night.',
    'Plans for the weekend: a forest walk, a film, maybe a museum.',
    'A short note about music we listened to while working.',
    'Reminders about birthdays and letters to friends.',
]


class Recall(unittest.TestCase):
    def setUp(self):
        self.t = TempState()
        den = self.t.path('den')
        os.makedirs(os.path.join(den, 'moments'))
        for i, line in enumerate(FILLER * 2):
            with open(os.path.join(den, f'note{i:02d}.md'), 'w', encoding='utf-8') as f:
                f.write(line + '\n')
        with open(os.path.join(den, 'amiga.md'), 'w', encoding='utf-8') as f:
            f.write('# Old machines\nWe loaded the Amiga cracktro from a floppy and watched the copper bars.\n')
        today = datetime.datetime.now(datetime.timezone.utc).astimezone().strftime('%Y-%m-%d')
        with open(os.path.join(den, 'moments', f'{today} Today.md'), 'w', encoding='utf-8') as f:
            f.write('Today we talked about the Amiga cracktro again.\n')
        self.t.cfg['den'] = den
        self.t.cfg['timezone'] = 'UTC'
        self.today = today

    def tearDown(self):
        self.t.cleanup()

    def hook(self, prompt):
        return recall.hook(self.t.cfg, io.StringIO(json.dumps({'prompt': prompt})))

    def test_rare_name_finds_its_file(self):
        results, _ = recall.search('Do you remember the Amiga cracktro we planned?', self.t.cfg)
        found = {r[1]: r[3] for r in results}
        self.assertIn('amiga.md', found)
        self.assertIn('Amiga', found['amiga.md'])
        self.assertEqual(len(found), 2)   # amiga.md and today's moment, nothing else

    def test_common_words_stay_silent(self):
        results, _ = recall.search('Thank you for the walk and the coffee this morning', self.t.cfg)
        self.assertEqual(results, [])

    def test_hook_prints_header_and_skips_today(self):
        self.t.cfg['timezone'] = 'UTC'
        self.t.cfg['recall']['skip_globs'] = ['moments/{today}*']
        out = self.hook('Do you remember the Amiga cracktro we planned last week?')
        self.assertTrue(out.startswith('Recall:'))
        self.assertIn('amiga.md', out)
        self.assertNotIn('moments/', out)

    def test_hook_ignores_notifications_and_short_messages(self):
        self.assertEqual(self.hook('<task-notification>Amiga cracktro</task-notification>'), '')
        self.assertEqual(self.hook('Amiga?'), '')

    def test_off_switch(self):
        os.makedirs(os.path.join(self.t.cfg['state_dir'], 'recall'), exist_ok=True)
        open(os.path.join(self.t.cfg['state_dir'], 'recall', 'OFF'), 'w').close()
        self.assertEqual(self.hook('Do you remember the Amiga cracktro we planned last week?'), '')

    def test_log_keeps_cues_not_messages(self):
        self.hook('Do you remember the Amiga cracktro we planned last week?')
        with open(os.path.join(self.t.cfg['state_dir'], 'recall', 'log.jsonl'), encoding='utf-8') as f:
            entry = json.loads(f.readline())
        self.assertNotIn('remember', json.dumps(entry))
        self.assertIn('amiga.md', entry['files'])

    def test_excluded_paths_are_never_read(self):
        self.t.cfg['recall']['exclude_path_pattern'] = 'amiga'
        results, _ = recall.search('Do you remember the Amiga cracktro we planned?', self.t.cfg)
        self.assertNotIn('amiga.md', [r[1] for r in results])

    def test_tiny_den_is_silent(self):
        tiny = TempState()
        try:
            os.makedirs(tiny.path('den'))
            with open(tiny.path('den', 'a.md'), 'w') as f:
                f.write('Amiga cracktro\n')
            tiny.cfg['den'] = tiny.path('den')
            self.assertEqual(recall.search('The Amiga cracktro', tiny.cfg)[0], [])
        finally:
            tiny.cleanup()


if __name__ == '__main__':
    unittest.main()
