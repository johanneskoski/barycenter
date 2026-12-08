"""Buffer: keep the conversation word for word, even after compaction.

Run from the Stop and PreCompact hooks. Claude Code passes the transcript path on stdin.
New transcript lines are copied unchanged into

    <state_dir>/buffer/<session>/<YYYY-MM-DD>.jsonl

Lines older than retention_hours are not copied, and day files that have not changed for
longer than that are deleted, so a line stays seven to eight days with the default. Cleanup
happens only when a hook runs. At PreCompact a marker line is added, so later tools can tell
where each compaction happened. The time of the human's latest own message is written to
<state_dir>/last_human.txt, which a scheduled wake-up can read.

The buffer is private: everything in the transcript, tool output included, is copied, so it
can hold anything a tool printed. Keep it out of repositories and away from helper agents.
The hook never writes to stdout and never fails: errors go to <state_dir>/errors.log.
"""
import datetime
import hashlib
import json
import os
import re
import sys
import time

from . import config
from .transcript import human_text

SESSION = re.compile(r'[A-Za-z0-9_-]{1,64}')


def _stamp(obj):
    value = obj.get('timestamp')
    if not value:
        return None
    try:
        return datetime.datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


def _line_id(obj, line):
    return obj.get('uuid') or hashlib.sha1(line.encode('utf-8')).hexdigest()


def session_name(value):
    """A safe folder name for the session: Claude Code's id, or 'unknown'."""
    value = str(value or '')
    return value if SESSION.fullmatch(value) else 'unknown'


def run(data, cfg, now=None):
    now = now or time.time()
    tz = config.timezone(cfg)
    path = data.get('transcript_path')
    session = session_name(data.get('session_id'))
    if not path or not os.path.exists(path):
        return
    root = config.private_dir(os.path.join(cfg['state_dir'], 'buffer'))
    folder = config.private_dir(os.path.join(root, session))
    limit = now - float(cfg['buffer']['retention_hours']) * 3600
    skip = cfg.get('skip_prefixes') or ()

    seen_path = os.path.join(folder, 'seen.txt')
    seen = {}
    if os.path.exists(seen_path):
        with open(seen_path, encoding='utf-8') as f:
            for row in f:
                parts = row.split()
                if len(parts) == 2:
                    try:
                        if float(parts[1]) >= limit:
                            seen[parts[0]] = float(parts[1])
                    except ValueError:
                        continue

    new, latest_human = {}, 0.0
    with open(path, encoding='utf-8', errors='replace') as f:
        for line in f:
            line = line.rstrip('\n')
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue   # usually the last line, still being written; the next run copies it
            if not isinstance(obj, dict):
                continue
            at = _stamp(obj) or now
            if at < limit:
                continue
            key = _line_id(obj, line)
            if key in seen:
                continue
            seen[key] = at
            day = datetime.datetime.fromtimestamp(at, tz).strftime('%Y-%m-%d')
            new.setdefault(day, []).append(line)
            if human_text(obj, skip):
                latest_human = max(latest_human, at)

    if data.get('hook_event_name') == 'PreCompact':
        marker = {'barycenter': 'PreCompact', 'trigger': data.get('trigger'),
                  'timestamp': datetime.datetime.fromtimestamp(now, datetime.timezone.utc).isoformat()}
        day = datetime.datetime.fromtimestamp(now, tz).strftime('%Y-%m-%d')
        new.setdefault(day, []).append(json.dumps(marker, ensure_ascii=False))

    for day, lines in new.items():
        target = os.path.join(folder, f'{day}.jsonl')
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, 'a', encoding='utf-8') as f:
            f.write('\n'.join(lines) + '\n')

    if latest_human:
        last_path = os.path.join(cfg['state_dir'], 'last_human.txt')
        earlier = 0.0
        try:
            with open(last_path, encoding='utf-8') as f:
                earlier = datetime.datetime.fromisoformat(f.read().split()[0]).timestamp()
        except (OSError, ValueError, IndexError):
            pass
        if latest_human > earlier:
            stamp = datetime.datetime.fromtimestamp(latest_human, tz).isoformat(timespec='seconds')
            config.write_private(last_path, stamp + '\n')

    tmp = seen_path + '.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        for key, at in seen.items():
            f.write(f'{key} {at:.0f}\n')
    os.replace(tmp, seen_path)

    # Retention: day files in every session folder that have not changed within the retention time.
    for name in os.listdir(root):
        sub = os.path.join(root, name)
        if not os.path.isdir(sub) or os.path.islink(sub):
            continue
        for file in os.listdir(sub):
            if file.endswith('.jsonl'):
                full = os.path.join(sub, file)
                if os.path.getmtime(full) < limit:
                    os.remove(full)


def main():
    cfg = None
    try:
        cfg = config.load()
        config.warn_once(cfg, 'buffer')
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
        run(data if isinstance(data, dict) else {}, cfg)
    except Exception as e:   # a hook must never fail
        config.log_error(cfg or config.load(), 'buffer', f'{type(e).__name__}: {e}')
    return 0
