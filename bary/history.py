"""History: read the buffer, and check quotes against it.

  barycenter.py read --since "2026-12-08 07:00" [--until ...] [--who human|claude] [--grep TEXT]
  barycenter.py quotes FILE... --since "2026-12-08 00:00" [--until ...] [--all] [--both]

read prints both voices word for word for a time range (in your timezone).

quotes checks that the words you put in someone's mouth are really theirs. A summary
quietly corrects typos and smooths wording, so a quote copied from a summary is not a
quote. For every quoted passage in the files, quotes looks for it in the human's own
messages in the buffer. By default it checks passages with a cue before them, such as
the human's name or a verb like "wrote" or "said" within 80 characters; --all checks
every pair of quotation marks. "...", "…" and "– –" split a quote into pieces, and each
piece must be found. Case, spacing, curly quotes and a final full stop are ignored.
Typos are not: a quote keeps them.

The buffer text stays in memory and is never written anywhere. quotes exits with 1 when
a quote was not found, so it can run before a commit.
"""
import datetime
import glob
import os
import re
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


def cue_pattern(cfg):
    words = CUE_WORDS + [re.escape(cfg['names'].get('human') or 'Human')]
    words += list((cfg.get('quotes') or {}).get('cues') or ())
    return re.compile(r'(?<![^\W_])(?:' + '|'.join(words) + r')[^"]{0,80}$')


def check(paths, corpus, cfg, every=False):
    """Quotes not found in the corpus: a list of (path, line number, quote), and the number checked."""
    cue = cue_pattern(cfg)
    missing, checked = [], 0
    for path in paths:
        with open(path, encoding='utf-8') as f:
            for number, line in enumerate(f, 1):
                line = line.replace('“', '"').replace('”', '"')
                if line.count('"') % 2:
                    continue
                for match in QUOTE.finditer(line):
                    if not every and not cue.search(line[:match.start()]):
                        continue
                    checked += 1
                    pieces = [p for p in PIECES.split(match.group(1)) if p.strip()]
                    if not all(normalise(p) in corpus for p in pieces):
                        missing.append((path, number, match.group(1)))
    return missing, checked


def header(who, at, cfg):
    return f'### {cfg["names"].get(who, who)}, {at.strftime("%Y-%m-%d %H:%M") if at else "time unknown"}'


def main_read(args, cfg):
    import argparse
    p = argparse.ArgumentParser(prog='barycenter.py read')
    p.add_argument('--since', required=True)
    p.add_argument('--until')
    p.add_argument('--who', choices=('human', 'claude'))
    p.add_argument('--grep')
    a = p.parse_args(args)
    tz = config.timezone(cfg)
    found = collect(cfg, parse_time(a.since, tz), parse_time(a.until, tz) if a.until else None)
    for who, at, text in found:
        if a.who and who != a.who:
            continue
        if a.grep and normalise(a.grep) not in normalise(text):
            continue
        print(header(who, at, cfg))
        print(text)
        print()
    return 0


def main_quotes(args, cfg):
    import argparse
    p = argparse.ArgumentParser(prog='barycenter.py quotes')
    p.add_argument('files', nargs='+')
    p.add_argument('--since', required=True)
    p.add_argument('--until')
    p.add_argument('--all', action='store_true', help='check every pair of quotation marks')
    p.add_argument('--both', action='store_true', help="also search Claude's messages")
    a = p.parse_args(args)
    tz = config.timezone(cfg)
    found = collect(cfg, parse_time(a.since, tz), parse_time(a.until, tz) if a.until else None)
    corpus = normalise(' \n '.join(t for who, _, t in found if a.both or who == 'human'))
    missing, checked = check(a.files, corpus, cfg, a.all)
    for path, number, quote in missing:
        print(f'{path}:{number}: {quote[:160]}')
    print(f'{checked} quotes checked, {len(missing)} not found in the buffer.')
    return 1 if missing else 0
