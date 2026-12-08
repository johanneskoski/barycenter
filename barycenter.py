#!/usr/bin/env python3
"""Barycenter command line. Claude Code hooks call this file with a subcommand.

  python3 -I barycenter.py buffer                  Stop and PreCompact hooks
  python3 -I barycenter.py recall --hook           UserPromptSubmit hook
  python3 -I barycenter.py recall "text" [--all]   try recall by hand
  python3 -I barycenter.py read --since "YYYY-MM-DD HH:MM" [--until ...] [--who human|claude] [--grep TEXT]
  python3 -I barycenter.py quotes FILE... --since "YYYY-MM-DD HH:MM" [--until ...] [--all] [--both]
  python3 -I barycenter.py guard delete           PreToolUse hook for Bash: asks about (or stops) deleting commands
  python3 -I barycenter.py guard time             PreToolUse hook for Edit, Write and Bash: stops times ahead of the clock
  python3 -I barycenter.py guard language         Stop hook: asks for the last message again in your own language
  python3 -I barycenter.py guard batch            PreToolUse hook for edits and Bash: stops dependent calls in one batch

-I runs Python in isolated mode, so nothing in the current folder can shadow a module.
This file adds only its own folder to the import path.

An unknown command prints this help and exits with 1, which Claude Code treats as an error
that does not stop anything, so a typo in the hook settings cannot block Claude.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from bary import buffer, config, guards, history, recall  # noqa: E402


def main(argv):
    command = argv[1] if len(argv) > 1 else ''
    if command == 'buffer':
        return buffer.main()
    if command == 'recall':
        return recall.main(argv[2:])
    if command == 'read':
        return history.main_read(argv[2:], config.load())
    if command == 'quotes':
        return history.main_quotes(argv[2:], config.load())
    if command == 'guard':
        return guards.main(argv[2:])
    print(__doc__.strip(), file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main(sys.argv))
