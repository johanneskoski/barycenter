"""Settings for all Barycenter tools.

The settings live in one JSON file. Barycenter looks for it in this order:
1. the path in the environment variable BARYCENTER_CONFIG
2. ~/.config/barycenter/config.json
If neither exists, the defaults below are used. A file only needs the keys
you want to change. See barycenter.example.json.
"""
import copy
import json
import os
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULTS = {
    # Private folder for the buffer, the return page and logs. Never put it in a repository.
    'state_dir': '~/.barycenter',
    # Your den: the folder of Markdown files you and Claude keep together. Used by recall.
    'den': '',
    'timezone': 'UTC',
    # How the return page names the two of you.
    'names': {'human': 'Human', 'claude': 'Claude'},
    # Messages that start with these are not the human's own words (for example scheduled wake-ups).
    'skip_prefixes': [],
    'buffer': {
        'retention_hours': 168,
    },
    'return': {
        'human_messages': 5,
        'claude_messages': 3,
        # Claude Code shows a hook's output in the conversation only up to 10,000 characters,
        # counted as JavaScript counts them (UTF-16). Stay safely below.
        'hook_budget': 9000,
        'min_kept': 600,
        # The long return page in state_dir is read with the Read tool, so it can be much longer.
        'long_budget': 100000,
        # Your own lines at the top of the hook output, for example the language you speak together
        # or what Claude should do first after waking up.
        'preamble': [],
    },
    'recall': {
        'max_files': 3,
        'extensions': ['.md'],
        'exclude_dirs': ['.git', 'node_modules', '__pycache__', '.obsidian'],
        # A regular expression for paths recall never reads, for example private or health notes.
        'exclude_path_pattern': '',
        # Glob patterns, relative to the den, that are skipped. {today} becomes today's date (YYYY-MM-DD).
        # Useful for today's diary, which echoes the conversation itself.
        'skip_globs': [],
        'stopwords': [],
        # Word beginnings that say nothing about the topic in your language, for example 'remembe'.
        'stop_prefixes': [],
        'min_message_chars': 25,
        'header': ('Recall: rare words in this message already appear in your den. '
                   'Look at these before you record anything as new:'),
    },
    'quotes': {
        # Extra regular expressions that mark a quote as the human's words, e.g. 'texted'.
        'cues': [],
    },
}


def _merge(base, extra):
    for key, value in (extra or {}).items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value
    return base


def config_path():
    return os.environ.get('BARYCENTER_CONFIG') or os.path.expanduser('~/.config/barycenter/config.json')


def load(path=None):
    """Defaults merged with the settings file. A missing or broken file means defaults."""
    cfg = copy.deepcopy(DEFAULTS)
    path = path or config_path()
    try:
        with open(path, encoding='utf-8') as f:
            _merge(cfg, json.load(f))
    except (OSError, ValueError):
        pass
    cfg['state_dir'] = os.path.expanduser(cfg['state_dir'])
    cfg['den'] = os.path.expanduser(cfg['den']) if cfg['den'] else ''
    return cfg


def timezone(cfg):
    try:
        return ZoneInfo(cfg.get('timezone') or 'UTC')
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo('UTC')


def private_dir(path):
    """Create a folder only you can read."""
    os.makedirs(path, mode=0o700, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def write_private(path, text):
    """Write a file only you can read (mode 600)."""
    private_dir(os.path.dirname(path))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        f.write(text)
    os.chmod(path, 0o600)
