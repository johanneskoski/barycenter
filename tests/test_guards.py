"""Tests for the delete and time guards. Made-up commands and texts only."""
import json
import os
import unittest

from bary import guards
from tests.helpers import TempState, assistant, text, tool, tool_result, user, write_jsonl


def bash(command, description=''):
    return {'tool_name': 'Bash', 'tool_input': {'command': command, 'description': description}}


class DeleteGuardTest(unittest.TestCase):
    def setUp(self):
        self.t = TempState()
        self.cfg = self.t.cfg
        self.cfg['guards']['delete']['mode'] = 'block'

    def tearDown(self):
        self.t.cleanup()

    def stopped(self, command):
        code, message, reply = guards.check_delete(bash(command), self.cfg)
        return code == 2

    def assert_all_stopped(self, commands):
        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(self.stopped(command))

    def test_plain_deletes_are_stopped(self):
        self.assert_all_stopped([
            'rm notes.md', 'rm -rf old/', '/bin/rm x', 'sudo rm x', 'FOO=1 env rm x', 'rmdir empty', 'unlink x',
            'shred -u secret.txt', 'cd /tmp && rm x', 'ls; rm x', 'timeout 5 rm x', 'nohup rm x &',
            'rm a \\\n  b', 'sudo \\\n  rm x'])

    def test_shell_keywords_do_not_hide_a_delete(self):
        self.assert_all_stopped([
            'if [ -d build ]; then rm -rf build; fi', 'for f in *.tmp; do rm "$f"; done',
            'while read f; do rm "$f"; done < list', 'test -d b && { rm -rf b; }', 'cd d && ! rm x',
            'if rm x; then echo ok; fi', 'f() { rm x; }; f', 'function f { rm x; }',
            'case "$1" in clean) rm -rf build;; esac'])

    def test_command_substitutions_are_read(self):
        self.assert_all_stopped(['echo "$(rm x)"', 'X="$(cd d && rm -rf build)"', 'echo "`rm x`"', 'echo $(rm x)',
                                 'diff <(rm x) y', 'echo "${X:-$(rm x)}"'])

    def test_heredocs_run_by_a_shell_or_python(self):
        self.assert_all_stopped([
            "bash <<'EOF'\nrm -rf x\nEOF", "python3 - <<'EOF'\nimport shutil; shutil.rmtree('d')\nEOF",
            'cat <<EOF | bash\nrm x\nEOF', "sudo sh -s <<'EOF'\nrm x\nEOF",
            "python3 <<'EOF'\nfrom os import remove\nremove('x')\nEOF",
            'cat <<EOF\n$(rm x)\nEOF', 'cat >> notes.md <<EOF\nRun `rm -rf build` to clean.\nEOF'])

    def test_a_quoted_heredoc_marker_keeps_the_body_as_text(self):
        self.assertFalse(self.stopped("cat >> notes.md <<'EOF'\nRun `rm -rf build` to clean, or $(rm x).\nEOF"))
        self.assertFalse(self.stopped('cat >> notes.md <<\\EOF\nRun `rm -rf build`.\nEOF'))

    def test_heredoc_markers_and_unfinished_heredocs(self):
        self.assert_all_stopped(['cat <<E-F\nbody\nE-F\nrm y', "echo '<<EOF'\nrm x", 'echo hi # see <<EOF\nrm x',
                                 'cat <<EOF\nnever closed\nrm x', 'cat <<-EOF\n\tbody\n\tEOF\nrm x'])

    def test_quoting(self):
        self.assert_all_stopped(["echo $'a\\'b'; rm x", "echo 'a\nb'; rm x", 'echo "a\nb"; rm x'])

    def test_prefixes_with_values(self):
        self.assert_all_stopped(['sudo -u bob rm x', 'timeout -s KILL 5 rm x', 'env -u FOO rm x',
                                 'exec -a name rm x', 'nice -n 10 rm x', 'sudo -- rm x', 'rm x 2>/dev/null'])

    def test_nested_shells_and_python(self):
        self.assert_all_stopped([
            'find . -name "*.tmp" -delete', 'find . -exec rm {} \\;', 'ls | xargs rm', 'git rm old.md',
            'git clean -fd', 'git -C repo clean --force', 'bash -c "rm x"', "sh -c 'cd /tmp; rm -r y'",
            'bash -c -- "rm x"', 'bash -ec "rm x"', "ls | xargs -I{} sh -c 'rm {}'", 'ls | xargs -I {} rm {}',
            "find . -name '*.pyc' -exec sh -c 'rm \"$1\"' _ {} \\;", 'find . -exec sudo rm {} \\;',
            "python3 -c \"import os; os.remove('x')\"", "python -c 'import shutil; shutil.rmtree(\"d\")'",
            "python3 -Bc \"import os; os.remove('x')\"", "python3 -c \"import os; os.system('rm -rf d')\"",
            "python3 -c \"import subprocess; subprocess.run(['rm', '-rf', 'd'])\"",
            "python3 -c \"from os import remove; remove('x')\"", "python3 -c 'from pathlib import Path; Path(\"x\").unlink()'",
            'eval "rm x"'])

    def test_harmless_commands_pass(self):
        for command in ['echo "rm x"', 'grep -n rm notes.md', 'mv x ~/.barycenter/trash/old/',
                        'git rm --cached secret.txt', 'git clean -n', 'git clean -n -f', 'git clean -nfd',
                        'git clean --dry-run -f', 'git rm -n x', 'rm --help', 'ls # rm x later',
                        "cat > script.sh <<'EOF'\nrm -rf build\nEOF", "cat <<'EOF' > notes.md\nrm the old draft\nEOF",
                        'python3 -c "print(1)"', 'find . -name "*.md"', 'find . -name "-delete"',
                        'git commit -m "remove rm usage"', 'echo $(date) rm x', 'command -v rm',
                        'docker run --rm image', 'npm rm left-pad', 'python3 build.py -c "rm x"',
                        'git commit -m "$(cat <<\'EOF\'\nRemove the rm calls\nEOF\n)"',
                        "bash -c 'echo hi' <<'EOF'\nrm x\nEOF"]:
            with self.subTest(command=command):
                self.assertFalse(self.stopped(command))

    def test_permission_comment_lets_its_own_line_through_and_is_logged(self):
        self.assertFalse(self.stopped('rm old.md  # delete-ok: Sam said yes at 14.02'))
        with open(os.path.join(self.cfg['state_dir'], 'guards.log'), encoding='utf-8') as f:
            log = f.read()
        self.assertIn('allowed with permission', log)
        self.assertIn('Sam said yes at 14.02', log)

    def test_permission_must_be_a_real_comment_on_the_same_line(self):
        self.assert_all_stopped([
            'echo "# delete-ok: x"; rm x', "git commit -m 'x # delete-ok: y'; rm x",
            'cat <<EOF\n# delete-ok: Sam said\nEOF\nrm x', 'rm x  # delete-ok: Sam said yes\nrm -rf everything',
            'rm x  # delete-ok:', 'rm x  # not delete-ok: nobody'])

    def test_block_message_suggests_a_trash_folder(self):
        code, message, reply = guards.check_delete(bash('rm x'), self.cfg)
        self.assertEqual((code, reply), (2, ''))
        self.assertIn(os.path.join(self.cfg['state_dir'], 'trash'), message)
        self.assertIn('delete-ok', message)

    def test_ask_mode_asks_the_human(self):
        self.cfg['guards']['delete']['mode'] = 'ask'
        code, message, reply = guards.check_delete(bash('rm x  # delete-ok: Sam'), self.cfg)
        self.assertEqual((code, message), (0, ''))
        output = json.loads(reply)['hookSpecificOutput']
        self.assertEqual((output['hookEventName'], output['permissionDecision']), ('PreToolUse', 'ask'))
        self.assertIn('rm', output['permissionDecisionReason'])
        self.assertEqual(guards.check_delete(bash('ls'), self.cfg), (0, '', ''))

    def test_other_tools_and_odd_input_are_ignored(self):
        for data in [{'tool_name': 'Write', 'tool_input': {'content': 'rm x'}}, {'tool_name': 'Bash', 'tool_input': 'rm x'},
                     {'tool_name': 'Bash', 'tool_input': {'command': ['rm', 'x']}}]:
            with self.subTest(data=data):
                self.assertEqual(guards.check_delete(data, self.cfg)[0], 0)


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
        code, _, _ = self.check('Edit', file_path=path, new_string=text, old_string=old)
        return code == 2

    def test_past_words_ahead_of_the_clock(self):
        self.assertTrue(self.stopped('The draft was finished at 10.50.'))
        self.assertTrue(self.stopped('Sent the letter 10:45'))
        self.assertTrue(self.stopped('It is now 10:59.'))
        self.assertFalse(self.stopped('The draft was finished at 10.30.'))
        self.assertFalse(self.stopped('Finished at 13.00 yesterday? No: finished 7.12. at 13.00'))

    def test_dates_are_not_read_as_times(self):
        for text in ['finished 8.12. and sent it on', 'Dates: 8.12. 11.12. 14.12.', 'Dates: 8.12., 11.12., 14.12.',
                     'The essay was published 11.12', 'finished 10.12 and sent it on', 'Trip 8.12–10.12',
                     'Published 8.12.2025 10.59']:
            with self.subTest(text=text):
                self.assertFalse(self.stopped(text))

    def test_numbers_are_not_read_as_times(self):
        for text in ['updated to version 11.12', 'fixed 11.20 issues', 'added 11.50 euros', 'Speedup was 12.5x',
                     'It ran 1.5x faster', 'zoom 11.2x']:
            with self.subTest(text=text):
                self.assertFalse(self.stopped(text))

    def test_plans_and_other_days_pass(self):
        for text in ['I will have it finished by 11.30', 'To be published at 12.00', 'It must be sent before 11.00',
                     'sent yesterday at 10.59', 'Next round 8.12. at 11.00', 'not finished yet; ready at 11.30',
                     '## 7.12.\n\nsent at 10.59', '7.12. A long day, and lots happened before it was finally sent at 10.59']:
            with self.subTest(text=text):
                self.assertFalse(self.stopped(text))

    def test_todays_date_with_a_time_ahead(self):
        self.assertTrue(self.stopped('First draft 8.12. klo 10.45 (731 words)'))
        self.assertTrue(self.stopped('First draft 2026-12-08 at 10:45'))
        self.assertTrue(self.stopped('ts 2026-12-08T10:59'))
        self.assertFalse(self.stopped('First draft 7.12. klo 10.45'))

    def test_written_header_is_reported_once(self):
        code, message, _ = self.check('Edit', file_path='/den/a.md', new_string='---\nwritten: 2026-12-08 10:59\n---',
                                      old_string='')
        self.assertEqual(code, 2)
        self.assertEqual(message.count('10:59'), 1)
        self.assertFalse(self.stopped('---\nwritten: 2026-12-07 10:59\n---'))
        self.assertFalse(self.stopped('---\nupdated: 2026-12-08 10:30\n---'))
        self.assertFalse(self.stopped('---\ntime: 2026-12-08 18:00\n---'))

    def test_range_and_estimate(self):
        self.assertTrue(self.stopped('Worked on it 10.30–10.50.'))
        self.assertFalse(self.stopped('Worked on it 10.10–10.30.'))
        self.assertTrue(self.stopped('Done at about 10.4x.'))
        self.assertFalse(self.stopped('Done at about 10.2x.'))

    def test_log_lines_only_in_log_files(self):
        self.assertTrue(self.stopped('- 10.45 Sam came home', path='/den/moments/2026-12-08.md'))
        self.assertTrue(self.stopped('- **10.45** Sam came home', path='/den/moments/2026-12-08.md'))
        self.assertFalse(self.stopped('- 10.45 Sam comes home', path='/den/plans.md'))
        self.assertFalse(self.stopped('- 10.30 Sam came home', path='/den/moments/2026-12-08.md'))

    def test_midnight_and_the_twelve_hour_clock(self):
        os.environ['BARYCENTER_NOW'] = '2026-12-08T23:50'
        self.assertTrue(self.stopped('finished at 00.05'))
        self.assertTrue(self.stopped('finished it at around 00.05'))
        self.assertTrue(self.stopped('- 00.05 went to bed', path='/den/moments/2026-12-08.md'))
        self.assertTrue(self.stopped('worked 23.30–00.10'))
        os.environ['BARYCENTER_NOW'] = '2026-12-09T00:10'
        self.assertFalse(self.stopped('finished at 23.55'))
        os.environ['BARYCENTER_NOW'] = '2026-12-08T10:41'
        self.assertFalse(self.stopped('sent at 11.30 pm'))
        self.assertTrue(self.stopped('sent at 10.45 am'))

    def test_only_new_text_counts(self):
        old = 'The draft was finished at 10.50.'
        self.assertFalse(self.stopped(old + ' And a typo fixed.', old=old))

    def test_bash_heredoc_is_checked(self):
        command = "cat >> moments/today.md <<'EOF'\n- 10.45 First draft ready\nEOF"
        code, message, _ = self.check('Bash', command=command)
        self.assertEqual(code, 2)
        self.assertIn('10.41', message)
        code, _, _ = self.check('Bash', command="python3 - <<'EOF'\nprint('Finished at 10.59')\nEOF")
        self.assertEqual(code, 2)

    def test_bash_reads_only_text_that_is_written(self):
        for command in ['grep -rn "finished at 10.45" notes/', 'git log --before="2026-12-08 11:00"',
                        'git commit -m "Fixed at 11.20"']:
            with self.subTest(command=command):
                self.assertEqual(self.check('Bash', command=command)[0], 0)
        self.assertEqual(self.check('Bash', command='echo "sent at 10.50" >> n.md')[0], 2)

    def test_same_call_passes_on_the_second_try(self):
        args = dict(file_path='/den/notes.md', new_string='Sent at 11.00', old_string='')
        self.assertEqual(self.check('Edit', **args)[0], 2)
        self.assertEqual(self.check('Edit', **args)[0], 0)
        self.assertEqual(self.check('Edit', **args)[0], 2)

    def test_retry_ignores_the_description(self):
        first = guards.check_time(bash('echo sent at 10.50 >> n.md', 'a'), self.cfg)
        second = guards.check_time(bash('echo sent at 10.50 >> n.md', 'b'), self.cfg)
        self.assertEqual((first[0], second[0]), (2, 0))

    def test_write_compares_with_the_existing_file(self):
        path = self.t.path('note.md')
        with open(path, 'w', encoding='utf-8') as f:
            f.write('Sent at 10.50')
        code, _, _ = self.check('Write', file_path=path, content='Sent at 10.50\nMore text.')
        self.assertEqual(code, 0)

    def test_finnish_words_through_settings(self):
        self.cfg['guards']['time']['past_words'] = ['valmistui', 'lähti']
        self.assertTrue(self.stopped('Luonnos valmistui klo 10.45.'))
        self.assertFalse(self.stopped('Luonnos valmistui klo 10.35.'))


TS = '2026-12-08T09:00:00.000Z'


class LanguageGuardTest(unittest.TestCase):
    def setUp(self):
        self.t = TempState()
        self.cfg = self.t.cfg
        language = self.cfg['guards']['language']
        language['name'] = 'Finnish'
        language['words'] = ['ja', 'ei', 'että', 'se', 'olen', 'sinä', 'minä', 'mutta', 'kun', 'tämä', 'nyt', 'kiitos']
        language['letters'] = 'äö'

    def tearDown(self):
        self.t.cleanup()

    def reply(self, final, active=False, human='Moi! Miten vartijoiden kanssa menee?'):
        path = self.t.path('transcript.jsonl')
        write_jsonl(path, [user(human, TS, 'u1'),
                           assistant([text('Katson testit.'), tool('Bash', command='ls')], TS, 'a1'),
                           tool_result(TS, 'u2'), assistant([text(final)], TS, 'a2')])
        code, message, reply = guards.check_language({'transcript_path': path, 'stop_hook_active': active}, self.cfg)
        self.assertEqual((code, message), (0, ''))
        return reply

    def test_a_message_in_english_is_sent_back(self):
        reply = json.loads(self.reply('I finished the guards and all the tests pass. The language guard is next, '
                                      'and I will tell you when it is ready.'))
        self.assertEqual(reply['decision'], 'block')
        self.assertIn('in Finnish', reply['reason'])

    def test_a_message_in_your_language_passes(self):
        self.assertEqual(self.reply('Vartijat ovat valmiit, ja kaikki testit menivät läpi. Seuraavaksi teen '
                                    'kielivahdin, ja kerron sinulle, kun se on valmis.'), '')

    def test_quotes_code_links_and_short_messages_pass(self):
        for final in ['Tässä luonnos:\n\n> I finished the guards and all the tests pass, and the language guard is next.',
                      'Ajoin tämän:\n```\nthe tests pass and it is ready for you to try, so we can go on\n```',
                      '🦊', 'Thanks, it is done.']:
            with self.subTest(final=final):
                self.assertEqual(self.reply(final), '')

    def test_quoted_passages_and_paths_are_not_counted(self):
        for final in ['Valmis. Katso /home/sam/the/notes for you.md ja commit "fix the bug and add tests to it" on tehty.',
                      'Lisäsin READMEen lauseen "This is the first version of the tool, and it is ready for you to try."',
                      'Lisäsin lauseen “This is the first version of the tool, and it is ready for you to try.”']:
            with self.subTest(final=final):
                self.assertEqual(self.reply(final), '')

    def test_english_that_the_human_wrote_or_asked_for_passes(self):
        english = 'I finished the guards and all the tests pass. The language guard is next, and it is ready.'
        self.assertEqual(self.reply(english, human='Please answer in English this time, it is for a friend of mine.'), '')

    def test_an_english_wake_up_is_not_the_human(self):
        self.cfg['skip_prefixes'] = ['[wake-up]']
        english = 'I finished the guards and all the tests pass. The language guard is next, and it is ready.'
        reply = self.reply(english, human='[wake-up] Time to look at the den and at the notes for today.')
        self.assertEqual(json.loads(reply)['decision'], 'block')

    def test_never_twice_in_a_row_and_off_until_set_up(self):
        english = 'I finished the guards and all the tests pass. The language guard is next, and it is ready.'
        self.assertEqual(self.reply(english, active=True), '')
        self.cfg['guards']['language']['name'] = ''
        self.assertEqual(self.reply(english), '')


class BatchGuardTest(unittest.TestCase):
    def setUp(self):
        self.t = TempState()
        self.cfg = self.t.cfg
        self.cfg['guards']['batch']['wait_seconds'] = 0.0
        self.path = self.t.path('transcript.jsonl')

    def tearDown(self):
        self.t.cleanup()

    def write(self, messages):
        """messages: (message id, [(call id, name, input)]). Each call is a line of its own, as in real transcripts."""
        lines = []
        for message_id, calls in messages:
            for call_id, name, tool_input in calls:
                lines.append({'type': 'assistant', 'message': {'id': message_id, 'role': 'assistant', 'content': [
                    {'type': 'tool_use', 'id': call_id, 'name': name, 'input': tool_input}]}})
        write_jsonl(self.path, lines)

    def check(self, call_id, name, tool_input):
        return guards.check_batch({'tool_name': name, 'tool_input': tool_input, 'tool_use_id': call_id,
                                   'transcript_path': self.path}, self.cfg)

    def test_two_edits_to_one_file_in_one_batch(self):
        first = {'file_path': '/den/notes.md', 'old_string': 'a', 'new_string': 'b'}
        second = {'file_path': '/den/notes.md', 'old_string': 'c', 'new_string': 'd'}
        self.write([('m1', [('t1', 'Edit', first), ('t2', 'Edit', second)])])
        self.assertEqual(self.check('t1', 'Edit', first)[0], 0)
        code, message, _ = self.check('t2', 'Edit', second)
        self.assertEqual(code, 2)
        self.assertIn('/den/notes.md', message)

    def test_lines_without_a_message_id_pass(self):
        first = {'file_path': '/den/notes.md', 'old_string': 'a', 'new_string': 'b'}
        second = {'file_path': '/den/notes.md', 'old_string': 'c', 'new_string': 'd'}
        commit = {'command': 'git commit -am "notes"'}
        self.write([(None, [('t1', 'Edit', first)]), (None, [('t2', 'Edit', second), ('t3', 'Bash', commit)])])
        self.assertEqual(self.check('t2', 'Edit', second)[0], 0)
        self.assertEqual(self.check('t3', 'Bash', commit)[0], 0)

    def test_the_same_file_by_another_spelling(self):
        first = {'file_path': '/den/notes.md', 'old_string': 'a', 'new_string': 'b'}
        second = {'file_path': '/den/../den/notes.md', 'old_string': 'c', 'new_string': 'd'}
        self.write([('m1', [('t1', 'Edit', first), ('t2', 'Edit', second)])])
        self.assertEqual(self.check('t2', 'Edit', second)[0], 2)

    def test_what_counts_as_a_commit(self):
        for command in ['git commit -m "x"', 'cd /den && git commit -am "notes"', 'git -C /den commit -m x',
                        'git -c user.name=Claude commit -m x', '/usr/bin/git commit -m x']:
            with self.subTest(command=command):
                self.assertTrue(guards._is_commit('Bash', {'command': command}))
        for command in ['ls .git/hooks/pre-commit', 'git log --oneline -5  # last commit', 'git log --grep=commit',
                        'echo "do not git commit yet"', 'git commit --dry-run', 'git show HEAD:commit.txt']:
            with self.subTest(command=command):
                self.assertFalse(guards._is_commit('Bash', {'command': command}))

    def test_a_commit_next_to_an_edit(self):
        edit = {'file_path': '/den/notes.md', 'old_string': 'a', 'new_string': 'b'}
        commit = {'command': 'cd /den && git commit -am "notes"'}
        self.write([('m1', [('t1', 'Edit', edit), ('t2', 'Bash', commit)])])
        self.assertEqual(self.check('t2', 'Bash', commit)[0], 2)

    def test_independent_calls_and_later_batches_pass(self):
        a, b, ls = {'file_path': '/den/a.md', 'content': 'x'}, {'file_path': '/den/b.md', 'content': 'y'}, {'command': 'ls'}
        later = {'file_path': '/den/a.md', 'old_string': 'x', 'new_string': 'z'}
        self.write([('m1', [('t1', 'Write', a), ('t2', 'Write', b), ('t3', 'Bash', ls)]), ('m2', [('t4', 'Edit', later)])])
        for call_id, name, tool_input in [('t2', 'Write', b), ('t3', 'Bash', ls), ('t4', 'Edit', later)]:
            with self.subTest(call=call_id):
                self.assertEqual(self.check(call_id, name, tool_input)[0], 0)

    def test_a_call_not_yet_in_the_transcript_passes(self):
        self.write([('m1', [('t1', 'Edit', {'file_path': '/den/a.md'})])])
        self.assertEqual(self.check('t9', 'Edit', {'file_path': '/den/a.md'})[0], 0)


class CommandLineTest(unittest.TestCase):
    def test_unknown_guard_does_not_stop_anything(self):
        self.assertEqual(guards.main(['tiem']), 1)


if __name__ == '__main__':
    unittest.main()
