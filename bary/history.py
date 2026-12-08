"""History: read the buffer, and check quotes against it.

  barycenter.py read --since "2026-12-08 07:00" [--until ...] [--who human|claude] [--grep TEXT]
  barycenter.py quotes FILE... --since "2026-12-08 00:00" [--until ...] [--all] [--both]

read prints both voices word for word for a time range (in your timezone).

quotes checks that the words you put in someone's mouth are really theirs. A summary
quietly corrects typos and smooths wording, so a quote copied from a summary is not a
quote. By default it checks passages in double quotation marks ("…" or “…”) that have a
cue within 80 characters before or after them: the human's name, or a verb like "wrote",
"said" or "asked". --all checks every such passage of at least six characters. Each passage
is looked up, word for word, in the human's own messages (--both adds Claude's). "...", "…"
and "– –" split a quote into pieces, and each piece must be found. Case, spacing, curly
quotes and a final full stop are ignored. Typos are not: a quote keeps them.

Not checked: single quotation marks, «guillemets», quotes that run over two lines, and lines
with an odd number of double quotation marks. Those lines are counted and reported.

The buffer text stays in memory and is never written anywhere. quotes exits with 1 when a
quote was not found and with 2 when there was nothing to search, so it can run before a commit.
"""
import argparse
import datetime
import glob
import os
import re
import sys
import unicodedata

from . import config
from .transcript import messages, parse_lines

CUE_WORDS = [
    r'said', r'says', r'wrote', r'writes', r'asked', r'asks', r'replied', r'answered', r'suggested', r'told', r'added',
    # Finnish, from the den these tools grew in
    r'kirjoit\w*', r'sano\w*', r'vastas\w*', r'kysy\w*', r'toivo\w*', r'ehdott\w*', r'lähetti', r'[Hh]än',
]
PIECES = re.compile(r'\s*(?:\.\.\.|…|– –)\s*')
QUOTE = re.compile(r'"([^"]{6,})"')


def parse_time(value, tz):
    for form in ('%Y-%m-%d %H:%M', '%Y-%m-%d'):
        try:
            return datetime.datetime.strptime(value, form).replace(tzinfo=tz)
        except ValueError:
            continue
    raise SystemExit(f'Use the form "YYYY-MM-DD HH:MM": {value}')


def collect(cfg, since, until=None):
    """Messages from the buffer between since and until (aware datetimes)."""
    first = (since - datetime.timedelta(days=1)).strftime('%Y-%m-%d')
    last = ((until or datetime.datetime.now(since.tzinfo)) + datetime.timedelta(days=1)).strftime('%Y-%m-%d')
    objects = []
    for path in sorted(glob.glob(os.path.join(cfg['state_dir'], 'buffer', '*', '*.jsonl'))):
        day = os.path.basename(path)[:10]
        if first <= day <= last:
            with open(path, encoding='utf-8', errors='replace') as f:
                objects.extend(parse_lines(f))
    found = messages(objects, config.timezone(cfg), cfg.get('skip_prefixes') or ())
    return [m for m in found if m[1] and m[1] >= since and (until is None or m[1] <= until)]


def normalise(text):
    text = unicodedata.normalize('NFC', text)
    for a, b in (('“', '"'), ('”', '"'), ('„', '"'), ('–', '-'), ('—', '-'), ('’', "'")):
        text = text.replace(a, b)
    return re.sub(r'\s+', ' ', text).lower().strip().rstrip('.!?,')


def cue_patterns(cfg):
    words = CUE_WORDS + [re.escape(cfg['names'].get('human') or 'Human')]
    words += list((cfg.get('quotes') or {}).get('cues') or ())
    alternatives = '|'.join(words)
    before = re.compile(r'(?<![^\W_])(?:' + alternatives + r')[^"]{0,80}$')
    after = re.compile(r'^[^"]{0,80}?(?<![^\W_])(?:' + alternatives + r')(?![^\W_])')
    return before, after


def found_in(piece, corpus):
    """Whole words of the piece appear, in order, inside one message."""
    pattern = re.compile(r'(?<![^\W_])' + re.escape(normalise(piece)) + r'(?![^\W_])')
    return any(pattern.search(message) for message in corpus)


def check(paths, corpus, cfg, every=False):
    """Check quotes against corpus, a list of normalised messages.

    Returns (missing, checked, skipped): missing is a list of (path, line number, quote),
    and skipped a list of (path, line number) for lines with unbalanced quotation marks.
    """
    before, after = cue_patterns(cfg)
    missing, skipped, checked = [], [], 0
    for path in paths:
        with open(path, encoding='utf-8') as f:
            for number, line in enumerate(f, 1):
                line = line.replace('“', '"').replace('”', '"')
                if line.count('"') % 2:
                    skipped.append((path, number))
                    continue
                for match in QUOTE.finditer(line):
                    if not every and not (before.search(line[:match.start()])
                                          or after.search(line[match.end():])):
                        continue
                    checked += 1
                    pieces = [p for p in PIECES.split(match.group(1)) if p.strip()]
                    if not all(found_in(p, corpus) for p in pieces):
                        missing.append((path, number, match.group(1)))
    return missing, checked, skipped


def header(who, at, cfg):
    return f'### {cfg["names"].get(who, who)}, {at.strftime("%Y-%m-%d %H:%M") if at else "time unknown"}'


def _settings(cfg):
    for warning in cfg.get('_warnings') or ():
        print(f'Barycenter settings: {warning}', file=sys.stderr)


def main_read(args, cfg):
    _settings(cfg)
    p = argparse.ArgumentParser(prog='barycenter.py read')
    p.add_argument('--since', required=True)
    p.add_argument('--until')
    p.add_argument('--who', choices=('human', 'claude'))
    p.add_argument('--grep')
    a = p.parse_args(args)
    tz = config.timezone(cfg)
    found = collect(cfg, parse_time(a.since, tz), parse_time(a.until, tz) if a.until else None)
    shown = 0
    for who, at, text in found:
        if a.who and who != a.who:
            continue
        if a.grep and normalise(a.grep) not in normalise(text):
            continue
        print(header(who, at, cfg))
        print(text)
        print()
        shown += 1
    if not shown:
        print('No messages in the buffer for that range.', file=sys.stderr)
    return 0


def main_quotes(args, cfg):
    _settings(cfg)
    p = argparse.ArgumentParser(prog='barycenter.py quotes')
    p.add_argument('files', nargs='+')
    p.add_argument('--since', required=True)
    p.add_argument('--until')
    p.add_argument('--all', action='store_true', help='check every quoted passage, cue or not')
    p.add_argument('--both', action='store_true', help="also search Claude's messages")
    a = p.parse_args(args)
    tz = config.timezone(cfg)
    found = collect(cfg, parse_time(a.since, tz), parse_time(a.until, tz) if a.until else None)
    corpus = [normalise(t) for who, _, t in found if a.both or who == 'human']
    print(f'Searched {len(corpus)} messages from the buffer.')
    if not corpus:
        print('Nothing to search: check --since, the timezone setting and that the buffer hook has run.',
              file=sys.stderr)
        return 2
    missing, checked, skipped = check(a.files, corpus, cfg, a.all)
    for path, number, quote in missing:
        print(f'{path}:{number}: {quote[:160]}')
    for path, number in skipped:
        print(f'{path}:{number}: skipped, unbalanced quotation marks')
    print(f'{checked} quotes checked, {len(missing)} not found in the buffer, {len(skipped)} lines skipped.')
    return 1 if missing else 0
