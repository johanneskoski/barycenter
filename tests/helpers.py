"""Builders for made-up transcript lines in the shape Claude Code writes them. No real data."""
import copy
import json
import os
import tempfile

from bary import config


def user(text, ts, uid, **extra):
    return {'type': 'user', 'message': {'role': 'user', 'content': text}, 'timestamp': ts, 'uuid': uid, **extra}


def tool_result(ts, uid):
    return {'type': 'user', 'message': {'role': 'user', 'content': [{'type': 'tool_result', 'content': 'ok'}]},
            'toolUseResult': {'stdout': 'ok'}, 'timestamp': ts, 'uuid': uid}


def assistant(blocks, ts, uid):
    return {'type': 'assistant', 'message': {'role': 'assistant', 'content': blocks}, 'timestamp': ts, 'uuid': uid}


def text(t):
    return {'type': 'text', 'text': t}


def tool(name, **inp):
    return {'type': 'tool_use', 'name': name, 'input': inp}


def stop(ts, uid):
    return {'type': 'system', 'subtype': 'stop_hook_summary', 'timestamp': ts, 'uuid': uid}


def queued(t, ts, uid, **extra):
    """A message sent while Claude was working. As in real transcripts, its files sit inside the attachment."""
    attachment = {'type': 'queued_command', 'prompt': t, 'origin': {'kind': 'human'}, **extra}
    return {'type': 'attachment', 'attachment': attachment, 'timestamp': ts, 'uuid': uid}


def write_jsonl(path, objects):
    with open(path, 'w', encoding='utf-8') as f:
        for o in objects:
            f.write(json.dumps(o, ensure_ascii=False) + '\n')


class TempState:
    """A temporary state folder and settings for one test."""

    def __init__(self, **overrides):
        self.dir = tempfile.TemporaryDirectory()
        self.cfg = copy.deepcopy(config.DEFAULTS)
        self.cfg['state_dir'] = os.path.join(self.dir.name, 'state')
        self.cfg['timezone'] = 'Europe/Helsinki'
        for key, value in overrides.items():
            if isinstance(value, dict):
                self.cfg[key].update(value)
            else:
                self.cfg[key] = value

    def path(self, *parts):
        return os.path.join(self.dir.name, *parts)

    def cleanup(self):
        self.dir.cleanup()
