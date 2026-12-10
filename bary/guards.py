"""Guards: hooks that catch four known mistakes before they happen (delete, time and batch run before a
tool call, language runs when Claude stops).

delete  Catches shell commands that would delete files. By default it asks the human: Claude
        Code shows a permission prompt with the reason, and the human allows or denies the
        command. In block mode it stops the command and suggests moving the files to a trash
        folder; a comment "# delete-ok: <who allowed it, and when>" at the end of the line that
        deletes lets that line through, and the permission is logged. Either way it is a
        reminder for an honest Claude, not a security barrier: a shell offers endless ways to
        delete a file, and the guard knows the common ones.

time    Stops a written time that is later than the clock. Claude has no clock of its own and
        tends to estimate: "finished at 10.45" when the clock says 10.41. The guard looks only
        at text that is new in this call, and only at times that should already be in the past:
        "written:" and "updated:" headers, words such as "finished" or "sent" before a time,
        today's date before a time, a range whose end is still ahead, estimates such as
        "at 10.4x", and lines of a log that start with a time. In shell commands it reads only
        text that is written somewhere: heredocs, and commands that write to a file. A time can
        be right even when it is ahead (a plan, another day), so the guard is a speed bump,
        not a wall: the same call passes if it is sent again within ten minutes.

language  A Stop hook. Notices when Claude's last message of a turn has drifted into English
        (or another language you name) though the two of you speak your own language, and
        asks Claude to write it again. It counts common short words, so it is a reminder, not a
        language detector. Quotes, code and links are left out, and short messages pass.

batch   Stops calls that depend on each other in one batch: two edits to the same file, or a
        commit next to an edit. Claude plans every call of a batch before any of them runs, so
        the second edit may act on a file that has changed, and the commit may save an edit that
        failed. The guard finds the batch in the transcript. The first call of a batch is often
        not written there yet when its hook runs, so the guard works on the later calls.

All guards read the hook input from stdin. If anything goes wrong inside a guard, the call is
let through and the error is logged.
"""
import bisect
import datetime
import hashlib
import json
import os
import re
import shlex
import sys
import time

from bary import config, transcript

# ---------------------------------------------------------------- reading shell code

SEPARATORS = set(';&|()\n')
KEYWORDS = {'if', 'then', 'else', 'elif', 'do', 'while', 'until', '{', '!'}
HEREDOC_OP = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]*)'|\"([^\"\n]*)\"|([^\s;&|<>()]+))")


class Part:
    """One simple command: its words, the line of its first word and whether it writes a file."""

    def __init__(self):
        self.words = []
        self.line = None
        self.writes = False


class Parsed:
    def __init__(self):
        self.parts = []
        self.nested = []      # (text, line): command substitutions, which the shell runs too
        self.comments = []    # (line, text)
        self.heredocs = []    # (line of the << operator, body)
        self.lines = []       # the code without heredoc bodies


def _closing(text, i, opener, closer):
    """Index of the closer that matches the opener at text[i], or -1."""
    depth, quote = 0, None
    while i < len(text):
        c = text[i]
        if quote:
            if c == '\\' and quote == '"':
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in ("'", '"'):
            quote = c
        elif c == '\\':
            i += 2
            continue
        elif c == opener:
            depth += 1
        elif c == closer:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def parse(text):
    """Split shell code into simple commands, quoting the way the shell does.

    Heredoc bodies are kept apart, comments and command substitutions are collected, and each
    command records whether it redirects its output to a file."""
    out = Parsed()
    src = text.split('\n')
    line_no = 0
    part = Part()
    word, in_word = [], False
    quote = None
    target = None          # 'out' after > and 'in' after <: the next word names a file

    def end_word():
        nonlocal word, in_word, target
        if in_word:
            w = ''.join(word)
            if target == 'out':
                if w != '/dev/null':
                    part.writes = True
            elif target is None:
                if part.line is None:
                    part.line = line_no
                part.words.append(w)
            target = None
        word, in_word = [], False

    def end_part():
        nonlocal part, target
        end_word()
        target = None
        if part.words:
            out.parts.append(part)
        part = Part()

    def substitution(line, i):
        """$(...) or `...` at line[i]: collect the command inside and return the index after it."""
        if line[i] == '`':
            j = line.find('`', i + 1)
            inner = line[i + 1:j]
        else:
            j = _closing(line, i + 1, '(', ')')
            inner = line[i + 2:j]
        if j == -1:
            return -1
        out.nested.append((inner, line_no))
        word.append(line[i:j + 1])
        return j + 1

    while line_no < len(src):
        line = src[line_no]
        out.lines.append(line)
        pending = []
        continued = False
        i, n = 0, len(line)
        while i < n:
            c = line[i]
            if quote == "'":
                if c == "'":
                    quote = None
                else:
                    word.append(c)
                i += 1
                continue
            if quote == 'ansi':                       # $'...', where \' does not end the quote
                if c == '\\' and i + 1 < n:
                    word.append(line[i + 1])
                    i += 2
                elif c == "'":
                    quote = None
                    i += 1
                else:
                    word.append(c)
                    i += 1
                continue
            if quote == '"':
                if c == '\\' and i + 1 < n:
                    word.append(line[i + 1])
                    i += 2
                    continue
                if c == '"':
                    quote = None
                    i += 1
                    continue
                if c == '`' or line.startswith('$(', i):
                    j = substitution(line, i)
                    if j != -1:
                        i = j
                        continue
                word.append(c)
                i += 1
                continue
            # outside quotes
            if c == '\\':
                if i + 1 < n:
                    word.append(line[i + 1])
                    in_word = True
                    i += 2
                else:
                    continued = True                  # backslash-newline joins the next line
                    i += 1
                continue
            if c == '$' and line[i + 1:i + 2] == "'":
                quote, in_word = 'ansi', True
                i += 2
                continue
            if c == '`' or line.startswith('$(', i):
                j = substitution(line, i)
                if j != -1:
                    in_word = True
                    i = j
                    continue
                if c == '`':
                    end_part()
                    i += 1
                    continue
            if c in ("'", '"'):
                quote, in_word = c, True
                i += 1
                continue
            if c == '#' and not in_word:
                out.comments.append((line_no, line[i:]))
                break
            if line.startswith('<<<', i):             # a here-string: the next word is input
                end_word()
                i += 3
                continue
            if line.startswith('<<', i):
                m = HEREDOC_OP.match(line, i)
                if m:
                    end_word()
                    bare = m.group(4)
                    quoted = bare is None or '\\' in bare      # a quoted marker turns off $( ) in the body
                    marker = bare.replace('\\', '') if bare is not None else (
                        m.group(2) if m.group(2) is not None else m.group(3))
                    pending.append((marker, m.group(1) == '-', quoted))
                    i = m.end()
                    continue
            if c in '<>':
                if in_word and ''.join(word).isdigit():
                    word, in_word = [], False         # the 2 in 2>, a file descriptor
                end_word()
                if line[i + 1:i + 2] == '&':
                    i += 2
                    while i < n and (line[i].isdigit() or line[i] == '-'):
                        i += 1
                    continue
                target = 'out' if c == '>' else 'in'
                i += 2 if c == '>' and line[i + 1:i + 2] in ('>', '|') else 1
                continue
            if c in SEPARATORS:
                end_part()
                i += 1
                continue
            if c.isspace():
                end_word()
                i += 1
                continue
            word.append(c)
            in_word = True
            i += 1
        if quote is not None:
            word.append('\n')
        elif not continued:
            end_part()
        op_line = line_no
        line_no += 1
        for marker, tabs, quoted in pending:
            start, body = line_no, []
            while line_no < len(src):
                candidate = src[line_no].lstrip('\t') if tabs else src[line_no]
                if candidate == marker:
                    line_no += 1
                    break
                body.append(src[line_no])
                line_no += 1
            else:
                line_no = start      # no end marker: read the rest as commands, to stay on the safe side
                continue
            text = '\n'.join(body)
            out.heredocs.append((op_line, text))
            if not quoted:           # the shell runs $( ) and `...` in the body of <<EOF
                out.nested += [(inner, op_line) for inner in _substitutions(text)]
    end_part()
    return out


def _substitutions(text):
    """The commands inside $( ) and `...` in text that is not shell code, such as a heredoc body."""
    found, i = [], 0
    while i < len(text):
        if text[i] == '\\':
            i += 2
            continue
        j = -1
        if text.startswith('$(', i):
            j = _closing(text, i + 1, '(', ')')
            if j != -1:
                found.append(text[i + 2:j])
        elif text[i] == '`':
            j = text.find('`', i + 1)
            if j != -1:
                found.append(text[i + 1:j])
        i = j + 1 if j != -1 else i + 1
    return found


def _name(word):
    return os.path.basename(word.lstrip('\\'))


# ---------------------------------------------------------------- delete guard

DELETERS = {'rm', 'rmdir', 'unlink', 'shred'}
PREFIXES = {'sudo', 'doas', 'env', 'nohup', 'time', 'command', 'exec', 'builtin', 'nice', 'ionice', 'stdbuf',
            'timeout', 'chronic'}
PREFIX_ARGS = {          # options of a prefix that take a value, as in sudo -u bob
    'sudo': {'-u', '-g', '-C', '-D', '-h', '-p', '-r', '-t', '-U', '-R', '-T', '--user', '--group', '--chdir',
             '--prompt', '--host', '--role', '--type', '--other-user', '--close-from'},
    'doas': {'-u', '-C'},
    'env': {'-u', '-C', '-S', '--unset', '--chdir', '--split-string'},
    'exec': {'-a'},
    'timeout': {'-s', '-k', '--signal', '--kill-after'},
    'nice': {'-n', '--adjustment'},
    'ionice': {'-c', '-n', '-p', '-P', '-u', '--class', '--classdata', '--pid', '--pgid', '--uid'},
    'stdbuf': {'-i', '-o', '-e', '--input', '--output', '--error'},
}
XARGS_ARGS = {'-a', '-d', '-E', '-I', '-L', '-n', '-P', '-s', '--arg-file', '--delimiter', '--eof', '--replace',
              '--max-lines', '--max-args', '--max-procs', '--max-chars', '--process-slot-var'}
FIND_ARGS = {'-name', '-iname', '-path', '-ipath', '-wholename', '-iwholename', '-regex', '-iregex', '-lname',
             '-ilname', '-type', '-xtype', '-user', '-group', '-perm', '-size', '-newer', '-samefile', '-inum',
             '-links', '-mtime', '-mmin', '-atime', '-amin', '-ctime', '-cmin', '-used', '-maxdepth', '-mindepth',
             '-printf', '-fprintf', '-fprint', '-fprint0', '-fls', '-fstype', '-context'}
SHELLS = {'bash', 'sh', 'zsh', 'dash', 'ksh'}
PYTHON = re.compile(r'^python(\d+(\.\d+)?)?$')
PY_DELETE = re.compile(r'\b(?:os\.(?:remove|unlink|rmdir|removedirs)|shutil\.rmtree)\s*\(|\.(?:unlink|rmdir)\s*\('
                       r'|\bfrom\s+(?:os|shutil)\s+import\b[^\n;]*\b(?:remove|unlink|rmdir|removedirs|rmtree)\b')
PY_SHELL = re.compile(r'\b(?:os\.system|os\.popen|subprocess\.(?:run|call|check_call|check_output|Popen))\s*\(\s*'
                      r'(\[\s*)?([\'"])(.*?)\2')
ASSIGNMENT = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*=')
DURATION = re.compile(r'^\d+(\.\d+)?[smhd]?$')


def _short_option_with(word, letter):
    return word.startswith('-') and not word.startswith('--') and letter in word[1:]


def python_deletes(code, depth=0):
    """What in this Python code would delete files, or None."""
    m = PY_DELETE.search(code)
    if m:
        return ' '.join(m.group(0).rstrip('( ').split())
    for m in PY_SHELL.finditer(code):
        if m.group(1):                       # a list: its first item is the program
            if _name(m.group(3)) in DELETERS:
                return 'running ' + _name(m.group(3))
        elif depth < 3:
            found = deletions(m.group(3), depth + 1)
            if found:
                return 'running ' + found[0][0]
    return None


def _check_part(words, depth):
    """Why this simple command would delete files, or None."""
    i = 0
    while i < len(words):
        w = words[i]
        if ASSIGNMENT.match(w) or w in KEYWORDS:
            i += 1
            continue
        if w == 'function':
            i += 2
            continue
        name = _name(w)
        if name not in PREFIXES:
            break
        if name == 'command' and any(x in ('-v', '-V') for x in words[i + 1:i + 3]):
            return None                      # command -v rm only asks where rm is
        takes_value = PREFIX_ARGS.get(name, set())
        i += 1
        while i < len(words):
            w = words[i]
            if w == '--':
                i += 1
                break
            if w in takes_value:
                i += 2
            elif w.startswith('-') or ASSIGNMENT.match(w) or (name == 'timeout' and DURATION.match(w)):
                i += 1
            else:
                break
    if i >= len(words):
        return None
    command, rest = _name(words[i]), words[i + 1:]
    if command in DELETERS:
        if rest and all(w in ('--help', '--version') for w in rest):
            return None
        return command
    if command == 'eval' and depth < 3:
        found = deletions(' '.join(rest), depth + 1)
        return 'eval ' + found[0][0] if found else None
    if command == 'xargs':
        j = 0
        while j < len(rest) and rest[j].startswith('-'):
            j += 2 if rest[j] in XARGS_ARGS else 1
        found = _check_part(rest[j:], depth + 1) if j < len(rest) and depth < 3 else None
        return 'xargs ' + found if found else None
    if command == 'find':
        for j, w in enumerate(rest):
            if j > 0 and rest[j - 1] in FIND_ARGS:
                continue                     # the value of -name and the like, not an action
            if w == '-delete':
                return 'find -delete'
            if w in ('-exec', '-execdir', '-ok', '-okdir') and depth < 3:
                end = next((k for k in range(j + 1, len(rest)) if rest[k] in (';', '+')), len(rest))
                found = _check_part(rest[j + 1:end], depth + 1)
                if found:
                    return f'find {w} {found}'
        return None
    if command == 'git':
        j = 0
        while j < len(rest) and rest[j].startswith('-'):
            j += 2 if rest[j] in ('-C', '-c', '--git-dir', '--work-tree', '--namespace') else 1
        if j < len(rest):
            sub, more = rest[j], rest[j + 1:]
            dry_run = any(m == '--dry-run' or _short_option_with(m, 'n') for m in more)
            if sub == 'rm' and '--cached' not in more and not dry_run:
                return 'git rm'
            if sub == 'clean' and not dry_run and any(m == '--force' or _short_option_with(m, 'f') for m in more):
                return 'git clean -f'
        return None
    if command in SHELLS and depth < 3:
        for j, w in enumerate(rest):
            if _short_option_with(w, 'c'):
                k = j + 1
                while k < len(rest) and rest[k].startswith('-') and rest[k] != '-':
                    k += 1
                if k < len(rest):
                    found = deletions(rest[k], depth + 1)
                    return f'{command} -c: {found[0][0]}' if found else None
                return None
        return None
    if PYTHON.match(command):
        for j, w in enumerate(rest):
            if w.endswith('.py'):
                return None                  # a script file: what it does is not in the command
            if w == '-c' or (_short_option_with(w, 'c') and w.endswith('c')):
                found = python_deletes(rest[j + 1], depth) if j + 1 < len(rest) else None
                return f'{command} -c: {found}' if found else None
    return None


def _reads_script(words):
    """'shell' or 'python' when this command runs a script that it reads from stdin, else None."""
    i = 0
    while i < len(words) and (ASSIGNMENT.match(words[i]) or words[i] in KEYWORDS or _name(words[i]) in PREFIXES):
        i += 1
    if i >= len(words):
        return None
    command, rest = _name(words[i]), words[i + 1:]
    options = [w for w in rest if w.startswith('-') and w not in ('-', '--')]
    others = [w for w in rest if not w.startswith('-')]
    if command in SHELLS:
        if any(_short_option_with(w, 'c') for w in options):
            return None
        return 'shell' if not others or any(_short_option_with(w, 's') for w in options) else None
    if PYTHON.match(command):
        if any(not w.startswith('--') and w[-1] in 'cm' for w in options):
            return None
        return 'python' if not others else None
    return None


def deletions(command, depth=0):
    """Everything in this shell code that would delete files: a list of (reason, line)."""
    parsed = parse(command)
    found = []
    for part in parsed.parts:
        reason = _check_part(part.words, depth)
        if reason:
            found.append((reason, part.line))
    if depth < 3:
        for text, line in parsed.nested:
            found += [(reason, line) for reason, _ in deletions(text, depth + 1)]
        for line, body in parsed.heredocs:
            readers = {_reads_script(p.words) for p in parsed.parts if p.line == line}
            if 'shell' in readers:
                found += [('heredoc run by a shell: ' + reason, line) for reason, _ in deletions(body, depth + 1)]
            if 'python' in readers:
                reason = python_deletes(body, depth)
                if reason:
                    found.append(('heredoc run by python: ' + reason, line))
    return found


def deletion(command):
    """The first reason this command would delete files, or None."""
    found = deletions(command)
    return found[0][0] if found else None


def check_delete(data, cfg):
    """(exit code, message for Claude on stderr, reply on stdout) for one PreToolUse call."""
    tool_input = data.get('tool_input')
    if data.get('tool_name') != 'Bash' or not isinstance(tool_input, dict):
        return 0, '', ''
    command = tool_input.get('command')
    if not isinstance(command, str) or not command.strip():
        return 0, '', ''
    found = deletions(command)
    if not found:
        return 0, '', ''
    settings = cfg['guards']['delete']
    reasons = ', '.join(dict.fromkeys(r for r, _ in found))
    short = ' '.join(command.split())[:160]
    if settings['mode'] != 'block':
        _log(cfg, 'delete', 'asked the human', f'{reasons}: {short}')
        reply = {'hookSpecificOutput': {
            'hookEventName': 'PreToolUse',
            'permissionDecision': 'ask',
            'permissionDecisionReason': (f'Barycenter: this command would delete files ({reasons}). '
                                         'Allow it only if you want these files deleted.')}}
        return 0, '', json.dumps(reply)
    word = settings['permission_comment']
    allowed = {line: text.strip() for line, text in parse(command).comments
               if re.match(r'#+\s*' + re.escape(word) + r':\s*\S', text)}
    if all(line in allowed for _, line in found):
        permissions = ' | '.join(dict.fromkeys(allowed[line] for _, line in found))
        _log(cfg, 'delete', 'allowed with permission', f'{permissions} | {reasons}: {short}')
        return 0, '', ''
    trash = os.path.expanduser(settings['trash']) if settings['trash'] else os.path.join(cfg['state_dir'], 'trash')
    folder = os.path.join(trash, _now(cfg).strftime('%Y-%m-%d_%H%M%S'))
    _log(cfg, 'delete', 'stopped', f'{reasons}: {short}')
    return 2, (f'Delete guard: this command would delete files ({reasons}). Nothing is deleted without '
               f"the human's permission, so move the files to the trash instead: mkdir -p {folder} "
               f'&& mv <path> {folder}/. If the human has explicitly allowed this delete, end the line '
               f'that deletes with the comment "# {word}: <who allowed it, and when>".'), ''


# ---------------------------------------------------------------- time guard

CLOCK = r'(?P<h>[01]?\d|2[0-3])(?P<sep>[.:])(?P<m>[0-5]\d)'
CANDIDATE = re.compile(r'(?:(?<![\w.:])|(?<=\dT))' + CLOCK + r'(?!\d)(?:[ \t]?(?P<ampm>[ap]\.?m\.?)(?!\w))?', re.I)
ESTIMATE = re.compile(r'(?<![\w.:])(?P<h>[01]?\d|2[0-3])[.:](?P<t>[0-5])x\b', re.I)
RANGE_START = re.compile(r'(?<![\w.:])(?P<h>[01]?\d|2[0-3])(?P<sep>[.:])(?P<m>[0-5]\d)[ \t]*[–—-][ \t]*$')
DATE_BEFORE = re.compile(r'(?:(?P<y>\d{4})-(?P<mo>\d{2})-(?P<d>\d{2})'
                         r'|(?<![\d.])(?P<d2>\d{1,2})\.(?P<mo2>\d{1,2})\.(?P<y2>\d{4})?)(?:T|[ \t,]*)$')
DATE_ANY = re.compile(r'(\d{4})-(\d{2})-(\d{2})|(?<![\d.])(\d{1,2})\.(\d{1,2})\.(\d{4})?')
LOG_LINE = re.compile(r'^[ \t]*(?:(?:[-*+]|\d+\.|#{1,6})[ \t]+)?(?:\*\*|__|\[)?$')
HEADING = re.compile(r'^[ \t]*#{1,6}[ \t].*$', re.M)


def _maybe_date(h, minute):
    """True when h.mm could also be read as a day and a month, such as 11.12."""
    return 1 <= h <= 31 and 1 <= minute <= 12


def _last_before(items, pos):
    """The text of the last (start, text) item that starts before pos, or None."""
    i = bisect.bisect_left(items, (pos,)) - 1
    return items[i][1] if i >= 0 else None


def _now(cfg):
    value = os.environ.get('BARYCENTER_NOW')    # for tests only: a fixed clock, such as 2026-12-08T10:41
    tz = config.timezone(cfg)
    if value:
        return datetime.datetime.fromisoformat(value).replace(tzinfo=tz)
    return datetime.datetime.now(tz)


def _same_day(y, mo, d, now):
    return (y is None or y == now.year) and (mo, d) == (now.month, now.day)


def _dates_in(text):
    """(year or None, month, day) for each date in the text."""
    found = []
    for m in DATE_ANY.finditer(text):
        if m.group(1):
            found.append((int(m.group(1)), int(m.group(2)), int(m.group(3))))
        else:
            d, mo = int(m.group(4)), int(m.group(5))
            if 1 <= d <= 31 and 1 <= mo <= 12:
                found.append((int(m.group(6)) if m.group(6) else None, mo, d))
    return found


def _start_of_last_words(text, count):
    starts = [m.start() for m in re.finditer(r'\S+', text)]
    return starts[-count] if len(starts) >= count else (starts[0] if starts else len(text))


def suspicious_times(new, old, now, settings, log_file=False):
    """Times in the new text (and not in the old) that should be past but are ahead of the clock.

    Returns a list of (matched text, reason)."""
    clock = now.hour * 60 + now.minute
    window = int(settings['window_minutes'])
    markers = {w.lower() for w in settings['time_markers']}
    past = [w.lower() for w in settings['past_words']]
    future = [w.lower() for w in settings['future_words']]
    headings = [(m.start(), m.group(0)) for m in HEADING.finditer(new)]
    found, taken = [], []

    def mentions(words, text):
        return any(re.search(r'(?<!\w)' + re.escape(w) + r'(?!\w)', text) for w in words)

    def ahead(t):                    # within the window ahead of the clock, also across midnight
        return 0 < (t - clock) % 1440 <= window

    def add(start, end, why):
        if any(start < e and s < end for s, e in taken):
            return                   # already reported as part of a longer match
        taken.append((start, end))
        text = new[start:end].strip()
        if text not in old:
            found.append((text, why))

    keys = '|'.join(re.escape(k) for k in settings['header_keys'])
    marker_re = '|'.join(re.escape(w) for w in settings['time_markers'])
    if keys:
        marker_part = rf'(?:(?:{marker_re})[ \t]+)?' if marker_re else ''
        header = re.compile(rf'^[ \t]*(?:{keys})[ \t]*:[ \t]*(\d{{4}})-(\d{{2}})-(\d{{2}})(?:T|[ \t]+){marker_part}{CLOCK}',
                            re.I | re.M)
        for m in header.finditer(new):
            t = int(m.group('h')) * 60 + int(m.group('m'))
            if _same_day(int(m.group(1)), int(m.group(2)), int(m.group(3)), now) and t > clock:
                add(m.start(), m.end(), 'the time of writing is later than the clock')

    for m in CANDIDATE.finditer(new):
        h, minute = int(m.group('h')), int(m.group('m'))
        ampm = (m.group('ampm') or '').lower().replace('.', '')
        if ampm == 'pm' and h < 12:
            h += 12
        elif ampm == 'am' and h == 12:
            h = 0
        t = h * 60 + minute
        line_start = new.rfind('\n', 0, m.start()) + 1
        before = new[line_start:m.start()]
        words = before.split()
        cut = 0                      # how many words before the time belong to its marker
        if words and before[-1:].isspace():
            if words[-1].lower() in markers:
                cut = 1
            elif len(words) > 1 and words[-2].lower() in markers and words[-1].isalpha():
                cut = 2              # "at around 10.59"
        clear = bool(cut) or m.group('sep') == ':' or bool(ampm)  # surely a time, not a number
        if m.group('sep') == '.' and not clear and _maybe_date(h, minute):
            continue                 # 8.12 or 11.12 may well be a date
        context = before[:_start_of_last_words(before, cut)] if cut else before
        if mentions(future, context[-60:].lower()):
            continue                 # a plan, or another day
        heading = _last_before(headings, line_start)
        if heading and any(not _same_day(y, mo, d, now) for y, mo, d in _dates_in(heading)):
            continue                 # under another day's heading
        dated = DATE_BEFORE.search(context)
        if dated:
            if dated.group('y'):
                y, mo, d = int(dated.group('y')), int(dated.group('mo')), int(dated.group('d'))
            else:
                y = int(dated.group('y2')) if dated.group('y2') else None
                mo, d = int(dated.group('mo2')), int(dated.group('d2'))
            if _same_day(y, mo, d, now) and clock < t <= clock + window:
                add(line_start + dated.start(), m.end(), "today's date with a time that is still ahead")
            continue
        if any(not _same_day(y, mo, d, now) for y, mo, d in _dates_in(context)):
            continue                 # another day's date earlier on the line
        if not ahead(t):
            continue
        if log_file and LOG_LINE.match(before):
            add(line_start, m.end(), 'a log line about something that already happened')
            continue
        rng = RANGE_START.search(context)
        if rng:
            start = int(rng.group('h')) * 60 + int(rng.group('m'))
            maybe_date = rng.group('sep') == '.' and _maybe_date(int(rng.group('h')), int(rng.group('m')))
            if not maybe_date and (clock - start) % 1440 <= 12 * 60:
                add(line_start + rng.start(), m.end(), 'the end of the range is still ahead')
            continue
        if clear and mentions(past, ' '.join(context.split()[-4:]).lower()):
            add(line_start + _start_of_last_words(before, 4), m.end(),
                'something that already happened, at a time still ahead')

    for m in ESTIMATE.finditer(new):
        line_start = new.rfind('\n', 0, m.start()) + 1
        before = new[line_start:m.start()]
        if not markers & {w.lower() for w in before.split()[-3:]} and not (log_file and LOG_LINE.match(before)):
            continue                 # 1.5x is a multiplier; "at about 10.4x" is a guessed time
        if mentions(future, before[-60:].lower()):
            continue
        if any(not _same_day(y, mo, d, now) for y, mo, d in _dates_in(before[-40:])):
            continue
        start = int(m.group('h')) * 60 + int(m.group('t')) * 10
        if start + 9 >= clock and start <= clock + window:
            add(m.start(), m.end(), 'an estimate: write the exact time from the clock')
    return found


WRITERS = {'tee', 'dd'}


def _bash_written(command):
    """The parts of shell code whose text ends up in a file: heredoc bodies, and the code itself
    when it redirects to a file or runs a writer such as tee, sed -i or python -c."""
    parsed = parse(command)
    texts = [body for _, body in parsed.heredocs if body]
    writes = False
    for part in parsed.parts:
        names = [_name(w) for w in part.words[:3]]
        if part.writes or any(n in WRITERS for n in names):
            writes = True
        elif names[0] in ('sed', 'perl') and any(w.startswith('-i') for w in part.words[1:]):
            writes = True
        elif PYTHON.match(names[0]) and '-c' in part.words:
            writes = True
    if writes:
        texts.append('\n'.join(parsed.lines))
    return texts


def _str(value):
    return value if isinstance(value, str) else ''


def _texts(name, tool_input):
    """Pairs of (new text, old text) to compare for one tool call."""
    if name == 'Edit':
        return [(_str(tool_input.get('new_string')), _str(tool_input.get('old_string')))]
    if name == 'MultiEdit':
        edits = tool_input.get('edits')
        return [(_str(e.get('new_string')), _str(e.get('old_string')))
                for e in (edits if isinstance(edits, list) else []) if isinstance(e, dict)]
    if name == 'Write':
        path, old = _str(tool_input.get('file_path')), ''
        try:
            if path and os.path.isfile(path) and os.path.getsize(path) < 5_000_000:
                with open(path, encoding='utf-8', errors='replace') as f:
                    old = f.read()
        except OSError:
            old = ''
        return [(_str(tool_input.get('content')), old)]
    if name == 'Bash':
        return [(text, '') for text in _bash_written(_str(tool_input.get('command')))]
    return []


def check_time(data, cfg):
    """(exit code, message for Claude on stderr, reply on stdout) for one PreToolUse call."""
    name = data.get('tool_name')
    tool_input = data.get('tool_input')
    if not isinstance(tool_input, dict):
        return 0, '', ''
    settings = cfg['guards']['time']
    pairs = _texts(name, tool_input)
    if not pairs:
        return 0, '', ''
    now = _now(cfg)
    target = _str(tool_input.get('command')) if name == 'Bash' else _str(tool_input.get('file_path'))
    log_file = False
    for pattern in settings['log_patterns']:
        try:
            log_file = log_file or bool(re.search(pattern, target))
        except re.error:
            pass                     # reported once when the settings are loaded
    found = []
    for new, old in pairs:
        found += suspicious_times(new, old, now, settings, log_file)
    if not found:
        return 0, '', ''
    # The retry key leaves out fields such as a Bash description, which Claude may reword.
    basis = json.dumps([name, target] + [new for new, _ in pairs], ensure_ascii=False)
    key = hashlib.sha256(basis.encode()).hexdigest()
    state_path = os.path.join(cfg['state_dir'], 'time_guard.json')
    try:
        with open(state_path, encoding='utf-8') as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    seconds = time.time()
    retry = float(settings['retry_seconds'])
    state = {k: v for k, v in state.items() if isinstance(v, (int, float)) and seconds - v < retry}
    listed = '; '.join(f'"{t}" ({why})' for t, why in found)
    if key in state:
        del state[key]
        config.write_private(state_path, json.dumps(state))
        _log(cfg, 'time', 'let through on the second try', listed)
        return 0, '', ''
    state[key] = seconds
    config.write_private(state_path, json.dumps(state))
    _log(cfg, 'time', 'stopped', listed)
    return 2, (f'Time guard: the text has {listed}, but the clock says {now.strftime("%H.%M")}. If you '
               'estimated when something happened or will be done, use the exact time from the clock '
               '(run date). If the time belongs to another day or to something still to come, send the '
               'same call again and it will pass.'), ''


# ---------------------------------------------------------------- language guard

WORD = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?")
CODE_BLOCK = re.compile(r'```.*?```', re.S)
INLINE_CODE = re.compile(r'`[^`\n]*`')
LINK = re.compile(r'\]\([^)]*\)|https?://\S+')
QUOTED = re.compile(r'"[^"\n]*"|“[^”\n]*”|„[^”“\n]*[”“]|«[^»\n]*»')
PATHISH = re.compile(r'\S*[/\\]\S*')


def _tail_lines(path, limit):
    with open(path, 'rb') as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        f.seek(max(0, size - limit))
        data = f.read().decode('utf-8', errors='replace')
    lines = data.split('\n')
    return lines[1:] if size > limit else lines      # the first line starts in the middle


def last_human(path, skip_prefixes=(), limit=2_000_000):
    """The human's latest message in the transcript, or ''. Scheduled wake-ups and the like are skipped."""
    for obj in reversed(list(transcript.parse_lines(_tail_lines(path, limit)))):
        text = transcript.human_text(obj, skip_prefixes)
        if text:
            return text
    return ''


def last_text(path, limit=2_000_000):
    """Claude's text after the last tool result or human message: the message that ends the turn."""
    pieces = []
    for obj in reversed(list(transcript.parse_lines(_tail_lines(path, limit)))):
        if obj.get('type') == 'user':
            break
        if obj.get('type') != 'assistant' or not isinstance(obj.get('message'), dict):
            continue
        content = obj['message'].get('content') or []
        if isinstance(content, str):
            content = [{'type': 'text', 'text': content}]
        for block in reversed(content):
            if isinstance(block, dict) and block.get('type') == 'text' and _str(block.get('text')).strip():
                pieces.append(block['text'])
    return '\n'.join(reversed(pieces))


def language_counts(text, settings):
    """(drift words, words of your language, all words) in a message, leaving out quotes, code and links."""
    text = CODE_BLOCK.sub(' ', text)
    text = '\n'.join(line for line in text.splitlines() if not line.lstrip().startswith('>'))
    text = LINK.sub(' ', INLINE_CODE.sub(' ', text))
    text = PATHISH.sub(' ', QUOTED.sub(' ', text))   # quoted passages and file paths are not your own words
    words = WORD.findall(text.lower().replace('\u2019', "'"))
    own_words = {w.lower() for w in settings['words']}
    letters = settings['letters'].lower()
    drift_words = {w.lower() for w in settings['drift_words']}
    own = sum(1 for w in words if w in own_words or (letters and any(c in letters for c in w)))
    drift = sum(1 for w in words if w in drift_words)
    return drift, own, len(words)


def check_language(data, cfg):
    """(exit code, message, reply on stdout) for one Stop hook call."""
    settings = cfg['guards']['language']
    if not settings['name'] or not (settings['words'] or settings['letters']):
        return 0, '', ''                 # not set up
    if data.get('stop_hook_active'):
        return 0, '', ''                 # Claude is already answering a stop: never loop
    path = data.get('transcript_path')
    if not isinstance(path, str) or not os.path.isfile(path):
        return 0, '', ''
    drift, own, total = language_counts(last_text(path), settings)
    if total < settings['min_words'] or drift < settings['min_drift'] or drift <= 2 * own:
        return 0, '', ''
    human = last_human(path, tuple(cfg.get('skip_prefixes') or ()))
    human_drift, human_own, _ = language_counts(human, settings)
    if human_drift > human_own:
        return 0, '', ''                 # the human wrote in that language, or asked for it
    name, other, human = settings['name'], settings['drift_name'], cfg['names']['human']
    _log(cfg, 'language', 'stopped', f'{other} {drift}, {name} {own}, words {total}')
    reason = (f'Language guard: your last message looks like {other} ({drift} common {other} words, {own} of '
              f'{name}). You and {human} speak {name}, so write the same message again in {name}. One short first '
              f'line such as "In {name}:" is enough. {other} that you mean to write belongs in a quote (lines that '
              'start with >) or a code block.')
    return 0, '', json.dumps({'decision': 'block', 'reason': reason}, ensure_ascii=False)


# ---------------------------------------------------------------- batch guard

EDITS = ('Edit', 'Write', 'MultiEdit', 'NotebookEdit')
GIT_OPTIONS_WITH_VALUE = {'-C', '-c', '--git-dir', '--work-tree', '--namespace', '--exec-path', '--config-env'}
TAIL = 6_000_000                         # bytes from the end of the transcript; images make lines long
MAX_WAIT = 2.0                           # seconds; the hook itself has a timeout of 10


def _is_commit(name, tool_input):
    """Whether a Bash call runs git commit: the subcommand itself, not a word in a message or a path."""
    command = _str((tool_input or {}).get('command'))
    if name != 'Bash' or 'commit' not in command:
        return False
    for part in re.split(r'[;&|\n]+', command):
        try:
            words = shlex.split(part, comments=True)
        except ValueError:
            words = part.split()
        for i, word in enumerate(words):
            if os.path.basename(word) != 'git':
                continue
            j = i + 1
            while j < len(words) and words[j].startswith('-'):
                j += 2 if words[j] in GIT_OPTIONS_WITH_VALUE else 1
            if j < len(words) and words[j] == 'commit' and '--dry-run' not in words[j + 1:]:
                return True
    return False


def _target(tool_input):
    tool_input = tool_input or {}
    path = _str(tool_input.get('file_path')) or _str(tool_input.get('notebook_path'))
    return os.path.normpath(path) if path else ''


def _tail(path):
    size = os.path.getsize(path)
    with open(path, 'rb') as f:
        f.seek(max(0, size - TAIL))
        return f.read()


def _calls(data):
    """Claude's tool calls in transcript data, in order: (message id, call id, name, input)."""
    calls = []
    for raw in data.split(b'\n'):
        if b'"tool_use"' not in raw or b'"assistant"' not in raw:
            continue
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(obj, dict) or obj.get('type') != 'assistant':
            continue
        message = obj.get('message') if isinstance(obj.get('message'), dict) else {}
        content = message.get('content') if isinstance(message.get('content'), list) else []
        for block in content:
            if isinstance(block, dict) and block.get('type') == 'tool_use':
                tool_input = block.get('input') if isinstance(block.get('input'), dict) else {}
                calls.append((message.get('id'), block.get('id'), block.get('name'), tool_input))
    return calls


def earlier_in_batch(path, call_id, wait):
    """The calls before this one in the same message, or None when this call is not in the transcript yet."""
    key, deadline = call_id.encode(), time.monotonic() + wait
    data = _tail(path)
    while key not in data:
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.02)
        data = _tail(path)
    calls = _calls(data)
    own = next((c for c in calls if c[1] == call_id), None)
    if own is None or not isinstance(own[0], str) or not own[0]:
        return None                      # without a message id the batch can't be known: pass, never block
    earlier = []
    for message_id, other_id, name, tool_input in calls:
        if other_id == call_id:
            break
        if message_id == own[0]:
            earlier.append((name, tool_input))
    return earlier


def batch_problem(name, tool_input, earlier):
    """Why this call should not share a batch with the earlier ones, or None."""
    if _is_commit(name, tool_input) and any(n in EDITS for n, _ in earlier):
        return 'a commit in the same batch as an edit'
    if name in EDITS and any(_is_commit(n, i) for n, i in earlier):
        return 'an edit in the same batch as a commit'
    if name in EDITS:
        target = _target(tool_input)
        if target and any(n in EDITS and _target(i) == target for n, i in earlier):
            return f'a second edit to {target} in the same batch'
    return None


def check_batch(data, cfg):
    """(exit code, message for Claude on stderr, reply on stdout) for one PreToolUse call."""
    name, tool_input = data.get('tool_name'), data.get('tool_input')
    if not isinstance(tool_input, dict) or not (name in EDITS or _is_commit(name, tool_input)):
        return 0, '', ''
    path, call_id = data.get('transcript_path'), data.get('tool_use_id')
    if not isinstance(path, str) or not os.path.isfile(path) or not isinstance(call_id, str) or not call_id:
        return 0, '', ''
    earlier = earlier_in_batch(path, call_id, min(float(cfg['guards']['batch']['wait_seconds']), MAX_WAIT))
    problem = batch_problem(name, tool_input, earlier) if earlier else None
    if not problem:
        return 0, '', ''
    _log(cfg, 'batch', 'stopped', problem)
    return 2, (f'Batch guard: this call is {problem}. Calls that depend on each other belong in separate '
               'batches, because every call of a batch was planned before the first one ran. Send this call '
               'again on its own, after the earlier ones have finished.'), ''


# ---------------------------------------------------------------- shared

def _log(cfg, guard, decision, details):
    try:
        stamp = datetime.datetime.now().isoformat(timespec='seconds')
        details = ' '.join(details.split())[:300]
        config.append_private(os.path.join(cfg['state_dir'], 'guards.log'), f'{stamp}\t{guard}\t{decision}\t{details}\n')
    except Exception:
        pass


CHECKS = {'delete': check_delete, 'time': check_time, 'language': check_language, 'batch': check_batch}


def main(args):
    which = args[0] if args else ''
    if which not in CHECKS:
        # Exit 1 is an error that does not stop the call: a typo in the hook settings must not
        # stop every tool call.
        print('usage: barycenter.py guard delete|time|language|batch   (a hook: reads the hook input from stdin)',
              file=sys.stderr)
        return 1
    cfg = None
    try:
        cfg = config.load()
        config.warn_once(cfg, 'guard')
        data = json.load(sys.stdin)
        if not isinstance(data, dict):
            return 0
        code, message, reply = CHECKS[which](data, cfg)
    except Exception as e:  # a guard never stops a call because of its own bug
        if cfg:
            config.log_error(cfg, 'guard ' + which, repr(e))
        return 0
    if reply:
        print(reply)
    if message:
        print(message, file=sys.stderr)
    return code
