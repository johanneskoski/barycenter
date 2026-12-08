"""Tests for the delete and time guards. Made-up commands and texts only."""
import os
import unittest

from bary import guards
from tests.helpers import TempState


def bash(command):
    return {'tool_name': 'Bash', 'tool_input': {'command': command}}


class DeleteGuardTest(unittest.TestCase):
    def setUp(self):
        self.t = TempState()
        self.cfg = self.t.cfg

    def tearDown(self):
        self.t.cleanup()

    def stopped(self, command):
        code, message = guards.check_delete(bash(command), self.cfg)
        return code == 2

    def test_plain_deletes_are_stopped(self):
        for command in ['rm notes.md', 'rm -rf old/', '/bin/rm x', 'sudo rm x', 'FOO=1 env rm x',
                        'rmdir empty', 'unlink x', 'shred -u secret.txt', 'cd /tmp && rm x', 'ls; rm x',
                        'timeout 5 rm x', 'nohup rm x &']:
            with self.subTest(command=command):
                self.assertTrue(self.stopped(command))

    def test_indirect_deletes_are_stopped(self):
        for command in ['find . -name "*.tmp" -delete', 'find . -exec rm {} \\;', 'ls | xargs rm',
                        'git rm old.md', 'git clean -fd', 'git -C repo clean --force',
                        'bash -c "rm x"', "sh -c 'cd /tmp; rm -r y'",
                        "python3 -c \"import os; os.remove('x')\"", "python -c 'import shutil; shutil.rmtree(\"d\")'"]:
            with self.subTest(command=command):
                self.assertTrue(self.stopped(command))

    def test_harmless_commands_pass(self):
        for command in ['echo "rm x"', 'grep -n rm notes.md', 'mv x ~/.barycenter/trash/old/',
                        'git rm --cached secret.txt', 'git clean -n', 'ls # rm x later',
                        "cat > script.sh <<'EOF'\nrm -rf build\nEOF", 'python3 -c "print(1)"',
                        'find . -name "*.md"', 'git commit -m "remove rm usage"']:
            with self.subTest(command=command):
                self.assertFalse(self.stopped(command))

    def test_permission_comment_lets_it_through_and_is_logged(self):
        self.assertFalse(self.stopped('rm old.md  # delete-ok: Sam said yes at 14.02'))
        with open(os.path.join(self.cfg['state_dir'], 'guards.log'), encoding='utf-8') as f:
            log = f.read()
        self.assertIn('allowed with permission', log)

    def test_message_suggests_the_trash_folder(self):
        code, message = guards.check_delete(bash('rm x'), self.cfg)
        self.assertEqual(code, 2)
        self.assertIn(os.path.join(self.cfg['state_dir'], 'trash'), message)
        self.assertIn('delete-ok', message)

    def test_other_tools_are_ignored(self):
        code, _ = guards.check_delete({'tool_name': 'Write', 'tool_input': {'content': 'rm x'}}, self.cfg)
        self.assertEqual(code, 0)


class TimeGuardTest(unittest.TestCase):
    def setUp(self):
        self.t = TempState()
        self.cfg = self.t.cfg
        self.cfg['guards']['time']['time_markers'] = ['at', 'klo']
        self.cfg['guards']['time']['log_patterns'] = ['moments/']
        os.environ['BARYCENTER_NOW'] = '2026-12-08T10:41'

    def tearDown(self):
        os.environ.pop('BARYCENTER_NOW', None)
        self.t.cleanup()

    def check(self, name, **tool_input):
        return guards.check_time({'tool_name': name, 'tool_input': tool_input}, self.cfg)

    def stopped(self, text, path='/den/notes.md', old=''):
        code, _ = self.check('Edit', file_path=path, new_string=text, old_string=old)
        return code == 2

    def test_past_words_ahead_of_the_clock(self):
        self.assertTrue(self.stopped('The draft was finished at 10.50.'))
        self.assertTrue(self.stopped('Sent the letter 10:45'))
        self.assertFalse(self.stopped('The draft was finished at 10.30.'))
        self.assertFalse(self.stopped('Finished at 13.00 yesterday? No: finished 7.12. at 13.00'))

    def test_a_date_is_not_read_as_a_time(self):
        self.assertFalse(self.stopped('finished 8.12. and sent it on'))

    def test_todays_date_with_a_time_ahead(self):
        self.assertTrue(self.stopped('First draft 8.12. klo 10.45 (731 words)'))
        self.assertTrue(self.stopped('First draft 2026-12-08 at 10:45'))
        self.assertFalse(self.stopped('First draft 7.12. klo 10.45'))
        self.assertFalse(self.stopped('Next round 8.12. at 11.00'))

    def test_written_header(self):
        self.assertTrue(self.stopped('---\nwritten: 2026-12-08 10:59\n---'))
        self.assertFalse(self.stopped('---\nwritten: 2026-12-07 10:59\n---'))
        self.assertFalse(self.stopped('---\nupdated: 2026-12-08 10:30\n---'))

    def test_range_and_estimate(self):
        self.assertTrue(self.stopped('Worked on it 10.30–10.50.'))
        self.assertFalse(self.stopped('Worked on it 10.10–10.30.'))
        self.assertTrue(self.stopped('Done at about 10.4x.'))
        self.assertFalse(self.stopped('Done at about 10.2x.'))

    def test_log_lines_only_in_log_files(self):
        self.assertTrue(self.stopped('- 10.45 Sam came home', path='/den/moments/2026-12-08.md'))
        self.assertFalse(self.stopped('- 10.45 Sam comes home', path='/den/plans.md'))
        self.assertFalse(self.stopped('- 10.30 Sam came home', path='/den/moments/2026-12-08.md'))

    def test_only_new_text_counts(self):
        old = 'The draft was finished at 10.50.'
        self.assertFalse(self.stopped(old + ' And a typo fixed.', old=old))

    def test_bash_heredoc_is_checked(self):
        command = "cat >> moments/today.md <<'EOF'\n- 10.45 First draft ready\nEOF"
        code, message = self.check('Bash', command=command)
        self.assertEqual(code, 2)
        self.assertIn('10.41', message)

    def test_same_call_passes_on_the_second_try(self):
        args = dict(file_path='/den/notes.md', new_string='Sent at 11.00', old_string='')
        self.assertEqual(self.check('Edit', **args)[0], 2)
        self.assertEqual(self.check('Edit', **args)[0], 0)
        self.assertEqual(self.check('Edit', **args)[0], 2)

    def test_write_compares_with_the_existing_file(self):
        path = self.t.path('note.md')
        with open(path, 'w', encoding='utf-8') as f:
            f.write('Sent at 10.50')
        code, _ = self.check('Write', file_path=path, content='Sent at 10.50\nMore text.')
        self.assertEqual(code, 0)

    def test_finnish_words_through_settings(self):
        self.cfg['guards']['time']['past_words'] = ['valmistui', 'lähti']
        self.assertTrue(self.stopped('Luonnos valmistui klo 10.45.'))
        self.assertFalse(self.stopped('Luonnos valmistui klo 10.35.'))


if __name__ == '__main__':
    unittest.main()
