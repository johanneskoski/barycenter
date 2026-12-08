"""Guards: PreToolUse hooks that stop two known mistakes before they happen.

delete  Stops shell commands that delete files and suggests moving them to a trash folder
        instead. In our den, nothing is deleted without the human's permission, and twice in
        one week a plain rm slipped through before this guard existed. A comment
        "# delete-ok: <who allowed it, and when>" in the command lets it through, and the
        permission is logged.

time    Stops a written time that is later than the clock. Claude has no clock of its own and
        tends to estimate times: "finished at 10.45" when the clock says 10.41. The guard looks
        only at text that is new in this call and at times that should already be in the past:
        lines of a log that start with a time, "written:" and "updated:" headers, words such as
        "finished" or "sent" followed by a time, today's date followed by a time, a range whose
        end is still ahead, and estimates such as "10.4x". A time can be right even when it is
        ahead (a plan, another day), so the guard is a speed bump, not a wall: the same call
        passes if it is sent again within ten minutes.

Both guards read the hook input from stdin, print their reason on stderr and exit with 2,
which tells Claude Code to stop the call and show the reason to Claude. If anything goes
wrong inside a guard, the call is let through and the error is logged.
"""
import datetime
import hashlib
import json
import os
import re
import sys
import time

from bary import config

# ---------------------------------------------------------------- delete guard

DELETERS = {'rm', 'rmdir', 'unlink', 'shred'}
PREFIXES = {'sudo', 'env', 'nohup', 'time', 'command', 'exec', 'builtin', 'nice', 'ionice', 'stdbuf', 'timeout'}
SHELLS = {'bash', 'sh', 'zsh', 'dash', 'ksh'}
PYTHON = re.compile(r'^python(\d+(\.\d+)?)?$')
PY_DELETE = re.compile(r'\b(os\.(remove|unlink|rmdir|removedirs)|shutil\.rmtree)\s*\(|\.(unlink|rmdir)\s*\(')
ASSIGNMENT = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*=')
HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")
SEPARATORS = set(';&|()\n`')


def without_heredocs(text):
    """Drop the bodies of heredocs: they are text written somewhere, not commands that run."""
    kept, waiting = [], []
    for line in text.split('\n'):
        if waiting:
            marker, tabs = waiting[0]
            if (line.lstrip('\t') if tabs else line) == marker:
                waiting.pop(0)
            continue
        kept.append(line)
        for m in HEREDOC.finditer(line):
            waiting.append((m.group(3), m.group(1) == '-'))
    return '\n'.join(kept)


def segments(text):
    """Split a command line into simple commands, each a list of words, the way a shell quotes them."""
    parts, words, word = [], [], []
    in_word = False
    quote = None
    i, n = 0, len(text)

    def end_word():
        nonlocal word, in_word
        if in_word:
            words.append(''.join(word))
        word, in_word = [], False

    def end_part():
        nonlocal words
        end_word()
        if words:
            parts.append(words)
        words = []

    while i < n:
        c = text[i]
        if quote == "'":
            if c == "'":
                quote = None
            else:
                word.append(c)
            i += 1
            continue
        if quote == '"':
            if c == '\\' and i + 1 < n:
                word.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                quote = None
            else:
                word.append(c)
            i += 1
            continue
        if c == '\\' and i + 1 < n:
            if text[i + 1] != '\n':
                word.append(text[i + 1])
                in_word = True
            i += 2
            continue
        if c in ("'", '"'):
            quote, in_word = c, True
        elif c == '#' and not in_word:
            j = text.find('\n', i)
            i = n if j == -1 else j
            continue
        elif c in SEPARATORS:
            end_part()
        elif c.isspace():
            end_word()
        else:
            word.append(c)
            in_word = True
        i += 1
    end_part()
    return parts


def _name(word):
    return os.path.basename(word.lstrip('\\'))


def _check_part(words, depth):
    i = 0
    while i < len(words) and ASSIGNMENT.match(words[i]):
        i += 1
    while i < len(words) and _name(words[i]) in PREFIXES:
        i += 1
        while i < len(words) and (words[i].startswith('-') or ASSIGNMENT.match(words[i])
                                  or re.match(r'^\d+(\.\d+)?[smhd]?$', words[i])):
            i += 1
    if i >= len(words):
        return None
    command, rest = _name(words[i]), words[i + 1:]
    if command in DELETERS:
        return command
    if command == 'xargs':
        return next(('xargs ' + _name(w) for w in rest if _name(w) in DELETERS), None)
    if command == 'find':
        if '-delete' in rest:
            return 'find -delete'
        for j, w in enumerate(rest):
            if w in ('-exec', '-execdir', '-ok', '-okdir') and j + 1 < len(rest) and _name(rest[j + 1]) in DELETERS:
                return f'find {w} {_name(rest[j + 1])}'
        return None
    if command == 'git':
        j = 0
        while j < len(rest) and rest[j].startswith('-'):
            j += 2 if rest[j] in ('-C', '-c', '--git-dir', '--work-tree', '--namespace') else 1
        if j < len(rest):
            sub, more = rest[j], rest[j + 1:]
            if sub == 'rm' and '--cached' not in more:
                return 'git rm'
            if sub == 'clean' and any(m == '--force' or (m.startswith('-') and not m.startswith('--') and 'f' in m)
                                      for m in more):
                return 'git clean -f'
        return None
    if command in SHELLS and depth < 3:
        for j, w in enumerate(rest):
            if (w == '-c' or (w.startswith('-') and not w.startswith('--') and w.endswith('c'))) and j + 1 < len(rest):
                return deletion(rest[j + 1], depth + 1)
        return None
    if PYTHON.match(command):
        for j, w in enumerate(rest):
            if w == '-c' and j + 1 < len(rest) and PY_DELETE.search(rest[j + 1]):
                return 'python -c with a delete call'
    return None


def deletion(command, depth=0):
    """What in this shell command would delete files, or None."""
    for part in segments(without_heredocs(command)):
        reason = _check_part(part, depth)
        if reason:
            return reason
    return None


def check_delete(data, cfg):
    """Returns (exit code, message) for one PreToolUse call."""
    if data.get('tool_name') != 'Bash':
        return 0, ''
    command = (data.get('tool_input') or {}).get('command') or ''
    if not isinstance(command, str) or not command.strip():
        return 0, ''
    reason = deletion(command)
    if not reason:
        return 0, ''
    settings = cfg['guards']['delete']
    short = ' '.join(command.split())[:160]
    word = re.escape(settings['permission_comment'])
    if re.search(r'#\s*' + word + r':\s*\S', command):
        _log(cfg, 'delete', 'allowed with permission', f'{reason}: {short}')
        return 0, ''
    trash = os.path.expanduser(settings['trash']) if settings['trash'] else os.path.join(cfg['state_dir'], 'trash')
    _log(cfg, 'delete', 'stopped', f'{reason}: {short}')
    return 2, (f'Delete guard: this command would delete files ({reason}). Nothing is deleted without '
               f'permission, so move the files to the trash instead: mkdir -p {trash}/<folder> first, then '
               f'mv <path> {trash}/<folder>/. If the human has explicitly allowed a permanent delete, add the '
               f'comment "# {settings["permission_comment"]}: <who allowed it, and when>" to the command.')


# ---------------------------------------------------------------- time guard

TIME = r'(?P<h>[01]?\d|2[0-3])[.:](?P<m>[0-5]\d)'
DATE = r'(?:(?P<y>\d{4})-(?P<mo>\d{2})-(?P<d>\d{2})|(?P<d2>\d{1,2})\.(?P<mo2>\d{1,2})\.(?P<y2>\d{4})?)'
OTHER_DATE = re.compile(r'(\d{4})-(\d{2})-(\d{2})|(\d{1,2})\.(\d{1,2})\.')


def _patterns(settings):
    markers = '|'.join(re.escape(w) for w in settings['time_markers']) or 'at'
    past = '|'.join(re.escape(w) for w in settings['past_words'])
    keys = '|'.join(re.escape(w) for w in settings['header_keys'])
    marked = rf'(?:(?:{markers})\s+)?'
    found = {
        'header': re.compile(rf'^[ \t]*(?:{keys})[ \t]*:[ \t]*(?P<y>\d{{4}})-(?P<mo>\d{{2}})-(?P<d>\d{{2}})'
                             rf'(?:[ T]+{marked}){TIME}', re.I | re.M),
        'dated': re.compile(rf'{DATE}[ \t,]+{marked}{TIME}(?![\d])', re.I),
        'range': re.compile(rf'(?<![\d.:]){marked}(?P<h1>[01]?\d|2[0-3])[.:](?P<m1>[0-5]\d)\s*[–-]\s*{TIME}(?![\d])',
                            re.I),
        'estimate': re.compile(rf'(?<![\d.:]){marked}(?P<h>[01]?\d|2[0-3])[.:](?P<t>[0-5])x\b', re.I),
        'line': re.compile(rf'^[ \t]*[-*][ \t]+{TIME}(?![\d.])', re.M),
    }
    if past:
        # With a marker ("at 10.50.") a full stop may follow; without one, "8.12." is a date, not a time.
        found['past'] = re.compile(
            rf'\b(?:{past})\b(?:[ \t]+[^\s]+){{0,3}}?[ \t]+'
            rf'(?:(?:{markers})[ \t]+(?P<h>[01]?\d|2[0-3])[.:](?P<m>[0-5]\d)(?![\d])'
            rf'|(?P<h2>[01]?\d|2[0-3])[.:](?P<m2>[0-5]\d)(?![\d.]))', re.I)
    return found


def _now(cfg):
    value = os.environ.get('BARYCENTER_NOW')    # for tests: 2026-12-08T10:41
    tz = config.timezone(cfg)
    if value:
        return datetime.datetime.fromisoformat(value).replace(tzinfo=tz)
    return datetime.datetime.now(tz)


def _other_date_before(text, start, now):
    """Is there a date other than today just before this time, on the same line?"""
    before = text[max(0, start - 30):start].split('\n')[-1]
    for m in OTHER_DATE.finditer(before):
        if m.group(1):
            day = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
            if day != (now.year, now.month, now.day):
                return True
        else:
            d, mo = int(m.group(4)), int(m.group(5))
            if 1 <= d <= 31 and 1 <= mo <= 12 and (d, mo) != (now.day, now.month):
                return True
    return False


def _future_word_before(text, start, words):
    before = text[max(0, start - 40):start].split('\n')[-1].lower()
    return any(re.search(r'\b' + re.escape(w.lower()) + r'\b', before) for w in words)


def _is_today(m, now):
    if m.groupdict().get('y'):
        return (int(m.group('y')), int(m.group('mo')), int(m.group('d'))) == (now.year, now.month, now.day)
    if m.groupdict().get('d2'):
        if m.group('y2') and int(m.group('y2')) != now.year:
            return False
        return (int(m.group('d2')), int(m.group('mo2'))) == (now.day, now.month)
    return True


def suspicious_times(new, old, now, settings, log_file=False):
    """Times in new text (and not in old) that should be past but are ahead of the clock.

    Returns a list of (matched text, reason)."""
    found = []
    clock = now.hour * 60 + now.minute
    window = int(settings['window_minutes'])
    patterns = _patterns(settings)

    def minutes(m, h='h', mi='m'):
        if m.group(h) is None:      # the unmarked alternative of the past pattern
            h, mi = h + '2', mi + '2'
        return int(m.group(h)) * 60 + int(m.group(mi))

    def time_start(m):
        return m.start('h') if m.group('h') is not None else m.start('h2')

    def ahead(t):
        return clock < t <= clock + window

    def seen(m):
        return m.group(0).strip() in old

    for m in patterns['header'].finditer(new):
        if not seen(m) and _is_today(m, now) and minutes(m) > clock:
            found.append((m.group(0).strip(), 'the written time is later than the clock'))
    for m in patterns['dated'].finditer(new):
        if seen(m) or not _is_today(m, now) or _future_word_before(new, m.start(), settings['future_words']):
            continue
        if ahead(minutes(m)):
            found.append((m.group(0).strip(), "today's date with a time that is still ahead"))
    if 'past' in patterns:
        for m in patterns['past'].finditer(new):
            if not seen(m) and not _other_date_before(new, time_start(m), now) and ahead(minutes(m)):
                found.append((m.group(0).strip(), 'something that already happened, at a time still ahead'))
    for m in patterns['range'].finditer(new):
        if seen(m) or _other_date_before(new, m.start(), now):
            continue
        start, end = minutes(m, 'h1', 'm1'), minutes(m)
        if start <= clock < end <= clock + window:
            found.append((m.group(0).strip(), 'the end of the range is still ahead'))
    for m in patterns['estimate'].finditer(new):
        if seen(m) or _other_date_before(new, m.start(), now):
            continue
        start = int(m.group('h')) * 60 + int(m.group('t')) * 10
        if start + 9 >= clock and start <= clock + window:
            found.append((m.group(0).strip(), 'an estimate: write the exact time from the clock'))
    if log_file:
        for m in patterns['line'].finditer(new):
            line_end = new.find('\n', m.start())
            line = new[m.start():line_end if line_end != -1 else len(new)].strip()
            if line not in old and ahead(minutes(m)):
                found.append((m.group(0).strip(), 'a log line about something that already happened'))
    seen_texts, unique = set(), []
    for item in found:
        if item[0] not in seen_texts:
            seen_texts.add(item[0])
            unique.append(item)
    return unique


def _texts(name, tool_input):
    """Pairs of (new text, old text) to compare for one tool call."""
    if name == 'Edit':
        return [(tool_input.get('new_string') or '', tool_input.get('old_string') or '')]
    if name == 'MultiEdit':
        return [(e.get('new_string') or '', e.get('old_string') or '') for e in tool_input.get('edits') or []]
    if name == 'Write':
        path, old = tool_input.get('file_path') or '', ''
        try:
            if path and os.path.isfile(path) and os.path.getsize(path) < 5_000_000:
                with open(path, encoding='utf-8', errors='replace') as f:
                    old = f.read()
        except OSError:
            old = ''
        return [(tool_input.get('content') or '', old)]
    if name == 'Bash':
        return [(tool_input.get('command') or '', '')]
    return []


def check_time(data, cfg):
    """Returns (exit code, message) for one PreToolUse call."""
    name = data.get('tool_name')
    tool_input = data.get('tool_input') or {}
    settings = cfg['guards']['time']
    pairs = _texts(name, tool_input)
    if not pairs:
        return 0, ''
    now = _now(cfg)
    target = (tool_input.get('file_path') or '') if name != 'Bash' else (tool_input.get('command') or '')
    log_file = any(re.search(p, target) for p in settings['log_patterns'])
    found = []
    for new, old in pairs:
        found += suspicious_times(new, old, now, settings, log_file)
    if not found:
        return 0, ''
    key = hashlib.sha256((str(name) + json.dumps(tool_input, sort_keys=True, ensure_ascii=False)).encode()).hexdigest()
    state_path = os.path.join(cfg['state_dir'], 'time_guard.json')
    try:
        with open(state_path, encoding='utf-8') as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    seconds = time.time()
    retry = float(settings['retry_seconds'])
    state = {k: v for k, v in state.items() if isinstance(v, (int, float)) and seconds - v < retry}
    listed = '; '.join(f'"{t}" ({why})' for t, why in found)
    if key in state:
        del state[key]
        config.write_private(state_path, json.dumps(state))
        _log(cfg, 'time', 'let through on the second try', listed)
        return 0, ''
    state[key] = seconds
    config.write_private(state_path, json.dumps(state))
    _log(cfg, 'time', 'stopped', listed)
    return 2, (f'Time guard: the text has {listed}, but the clock says {now.strftime("%H.%M")}. If you '
               'estimated when something happened or will be done, use the exact time from the clock '
               '(run date). If the time belongs to another day or to something still to come, send the '
               'same call again and it will pass.')


# ---------------------------------------------------------------- shared

def _log(cfg, guard, decision, details):
    try:
        stamp = datetime.datetime.now().isoformat(timespec='seconds')
        details = ' '.join(details.split())[:300]
        config.append_private(os.path.join(cfg['state_dir'], 'guards.log'), f'{stamp}\t{guard}\t{decision}\t{details}\n')
    except Exception:
        pass


CHECKS = {'delete': check_delete, 'time': check_time}


def main(args):
    which = args[0] if args else ''
    if which not in CHECKS:
        print('usage: barycenter.py guard delete|time   (a PreToolUse hook: reads the hook input from stdin)',
              file=sys.stderr)
        return 2
    cfg = None
    try:
        cfg = config.load()
        config.warn_once(cfg, 'guard')
        data = json.load(sys.stdin)
        if not isinstance(data, dict):
            return 0
        code, message = CHECKS[which](data, cfg)
    except Exception as e:  # a guard never blocks because of its own bug
        if cfg:
            config.log_error(cfg, 'guard ' + which, repr(e))
        return 0
    if code:
        print(message, file=sys.stderr)
    return code
