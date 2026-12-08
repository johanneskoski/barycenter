import unittest
from zoneinfo import ZoneInfo

from bary.transcript import human_text, messages, u16
from tests.helpers import assistant, queued, stop, text, tool, tool_result, user

TZ = ZoneInfo('UTC')


class HumanText(unittest.TestCase):
    def test_plain_message(self):
        self.assertEqual(human_text(user('Good morning', 't', 'u')), 'Good morning')

    def test_system_reminder_is_removed(self):
        o = user('<system-reminder>internal</system-reminder>Hello there', 't', 'u')
        self.assertEqual(human_text(o), 'Hello there')

    def test_only_reminder_is_not_a_message(self):
        self.assertIsNone(human_text(user('<system-reminder>internal</system-reminder>', 't', 'u')))

    def test_a_message_may_start_with_angle_bracket(self):
        self.assertEqual(human_text(user('<3 thank you so much', 't', 'u')), '<3 thank you so much')
        self.assertEqual(human_text(user('<div>pasted html</div>', 't', 'u')), '<div>pasted html</div>')

    def test_slash_command_lines_are_not_messages(self):
        self.assertIsNone(human_text(user('<command-name>/clear</command-name>', 't', 'u')))
        self.assertIsNone(human_text(user('<local-command-stdout>done</local-command-stdout>', 't', 'u')))

    def test_origin_other_than_human_is_not_the_human(self):
        self.assertIsNone(human_text(user('Task finished', 't', 'u', origin={'kind': 'task-notification'})))
        self.assertEqual(human_text(user('Hello', 't', 'u', origin={'kind': 'human'})), 'Hello')

    def test_tool_results_meta_and_summary_are_not_messages(self):
        self.assertIsNone(human_text(tool_result('t', 'u')))
        self.assertIsNone(human_text(user('meta', 't', 'u', isMeta=True)))
        self.assertIsNone(human_text(user('This session is being continued', 't', 'u', isCompactSummary=True)))

    def test_skip_prefix(self):
        self.assertIsNone(human_text(user('[wake] Check the window', 't', 'u'), ('[wake]',)))
        self.assertEqual(human_text(user('Wake up!', 't', 'u'), ('[wake]',)), 'Wake up!')

    def test_images_are_counted(self):
        o = user([{'type': 'text', 'text': 'Look'}, {'type': 'image'}, {'type': 'image'}], 't', 'u')
        self.assertEqual(human_text(o), 'Look\n[2 images]')

    def test_queued_message_counts(self):
        self.assertEqual(human_text(queued('One more thing', 't', 'q')), 'One more thing')

    def test_interrupt_marker_is_not_a_message(self):
        self.assertIsNone(human_text(user('[Request interrupted by user]', 't', 'u')))


class Messages(unittest.TestCase):
    def test_commentary_before_tool_call_is_not_a_message(self):
        lines = [
            user('Can you check the logs?', '2026-12-08T06:00:00Z', 'u1'),
            assistant([text('Let me look.'), tool('Bash', command='ls')], '2026-12-08T06:00:05Z', 'a1'),
            tool_result('2026-12-08T06:00:06Z', 't1'),
            assistant([text('The logs are clean.')], '2026-12-08T06:00:09Z', 'a2'),
            stop('2026-12-08T06:00:10Z', 's1'),
            queued('Thanks!', '2026-12-08T06:01:00Z', 'q1'),
            assistant([tool('SendUserMessage', message='Starting the next step now.')], '2026-12-08T06:01:05Z', 'a3'),
            assistant([text('All done.')], '2026-12-08T06:02:00Z', 'a4'),
        ]
        got = [(who, t) for who, _, t in messages(lines, TZ)]
        self.assertEqual(got, [
            ('human', 'Can you check the logs?'),
            ('claude', 'The logs are clean.'),
            ('human', 'Thanks!'),
            ('claude', 'Starting the next step now.'),
            ('claude', 'All done.'),
        ])

    def test_image_paths_follow_the_message(self):
        o = user([{'type': 'text', 'text': 'A photo'}, {'type': 'image'}], '2026-12-08T06:00:00Z', 'u1',
                 savedFiles=[{'path': '/tmp/photo.png'}])
        (who, _, t), = messages([o], TZ)
        self.assertEqual(t, 'A photo\n[1 image]\nImage: /tmp/photo.png')

    def test_image_paths_of_a_mid_turn_message(self):
        o = queued([{'type': 'image'}, {'type': 'image'}], '2026-12-08T06:00:00Z', 'q1',
                   savedFiles=[{'path': '/tmp/a.png'}, {'path': '/tmp/b.png'}])
        (who, _, t), = messages([o], TZ)
        self.assertEqual(t, '[2 images]\nImage: /tmp/a.png\nImage: /tmp/b.png')

    def test_duplicates_are_removed(self):
        o = user('Same words', '2026-12-08T06:00:00Z', 'u1')
        self.assertEqual(len(messages([o, dict(o)], TZ)), 1)

    def test_u16_counts_emoji_twice(self):
        self.assertEqual(u16('a🦊'), 3)


if __name__ == '__main__':
    unittest.main()
