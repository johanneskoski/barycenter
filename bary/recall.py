"""Recall: from a cue to a memory.

Part of every long conversation falls away at compaction. The words are still in the
den, but no one reads them unless something points there. Recall is that pointer. Run
from the UserPromptSubmit hook, it picks the rare words from the human's message and
tells Claude which den files already contain them. For a person, a cue wakes a memory.
Here a cue wakes a file name.

Usage:
  barycenter.py recall "some text" [--all]   by hand
  barycenter.py recall --hook                as the UserPromptSubmit hook (message on stdin)

How it picks words: acronyms (BBS) and capitalised words in mid-sentence (Amiga) count as
names. From other words of at least six letters it keeps the first 70 percent, so that
inflected forms still match (memories, memory). Each word is weighted by how rare it is
in the den. A file is named only when several rare words or one rare name match it, and
long files are weighted down, because they match almost anything.

The hook names at most max_files files with one matching line each, and says nothing when
the matches are weak. The index and a log of cue words (never the messages) live in
<state_dir>/recall/. Create the file <state_dir>/recall/OFF to pause the hook.
"""
import bisect
import datetime
import fnmatch
import json
import math
import os
import re
import sys

from . import config
from .transcript import SYSTEM_TAGS

WORD = re.compile(r'[^\W_][\w\-]*')
TOKEN = re.compile(r'[^\W_]+')
MAX_FILE_BYTES = 2_000_000
MIN_FILES = 5   # below this the den is too small to tell rare words from common ones

# Short lists of everyday words. Add your own in the setting recall.stopwords.
STOPWORDS = set('''
a about after again all also always an and any are around as at back be because been before being
between both but by can could did do does doing done down during each even every few for from get
got had has have having he her here hers him his how however i if in into is it its just know
like make many may me might more most much must my never no not now of off often on once one only
or other our out over own please really said same say says see she should since so some still
such than thank thanks that the their them then there these they thing things think this those
though through to today together too under until up very want was way we well were what when
where which while who whom why will with without would yes yet you your yours
ja tai mutta että kun jos niin myös vielä sitten nyt tämä tuo se ne he me te minä sinä hän olen
olet on olemme ovat oli olisi voisi voimme voisin kiitos kanssa ensin kohta siellä täällä ehkä
vaan vain kaikki jotain mitään joka mikä ihan aika tosi oikein todella tuntuu sinusta minusta
pian vähän hyvää kivaa
'''.split())


def hints(text, stopwords, stop_prefixes=()):
    """Cue prefixes from a message: {prefix: is_name}."""
    found = {}
    for match in WORD.finditer(text):
        before = text[:match.start()].rstrip()
        sentence_start = not before or before[-1] in '.!?:"\'(>'
        for i, part in enumerate(match.group().split('-')):
            low = part.lower()
            if not part or low in stopwords or low.isdigit() or (stop_prefixes and low.startswith(stop_prefixes)):
                continue
            if part.isupper() and len(part) >= 3:
                found[low] = True
            elif part[0].isupper() and len(part) >= 4 and not (sentence_start and i == 0):
                found[low[:max(4, len(low) - 2)]] = True
            elif len(part) >= 6:
                found.setdefault(low[:max(5, int(len(low) * 0.7))], False)
    return found


def den_files(cfg):
    den, rc = cfg['den'], cfg['recall']
    if not den or not os.path.isdir(den):
        return
    exclude = set(rc.get('exclude_dirs') or ())
    pattern = re.compile(rc['exclude_path_pattern'], re.I) if rc.get('exclude_path_pattern') else None
    extensions = tuple(rc.get('extensions') or ('.md',))
    for root, dirs, files in os.walk(den):
        dirs[:] = sorted(d for d in dirs if d not in exclude)
        for name in sorted(files):
            if not name.endswith(extensions):
                continue
            full = os.path.join(root, name)
            rel = os.path.relpath(full, den)
            if pattern and pattern.search(rel):
                continue
            yield rel, full


def index(cfg):
    """Words per den file. Only changed files are read again."""
    home = config.private_dir(os.path.join(cfg['state_dir'], 'recall'))
    path = os.path.join(home, 'index.json')
    try:
        with open(path, encoding='utf-8') as f:
            old = json.load(f)
    except (OSError, ValueError):
        old = {}
    new, changed = {}, False
    for rel, full in den_files(cfg):
        try:
            mtime = os.path.getmtime(full)
            if os.path.getsize(full) > MAX_FILE_BYTES:
                continue
        except OSError:
            continue
        if rel in old and old[rel][0] == mtime:
            new[rel] = old[rel]
            continue
        try:
            with open(full, encoding='utf-8', errors='ignore') as f:
                words = sorted(set(TOKEN.findall(f.read().lower())))
        except OSError:
            continue
        new[rel] = [mtime, words]
        changed = True
    if changed or len(new) != len(old):
        config.write_private(path, json.dumps(new, ensure_ascii=False))
    return {rel: value[1] for rel, value in new.items()}


def search(text, cfg, limit=None, skip=lambda rel: False):
    """Best matching files: a list of (score, path, matched cues, line), and the rarity of each cue."""
    rc = cfg['recall']
    stop = STOPWORDS | {w.lower() for w in rc.get('stopwords') or ()}
    cue = hints(text, stop, tuple(rc.get('stop_prefixes') or ()))
    if not cue:
        return [], {}
    files = {rel: words for rel, words in index(cfg).items() if not skip(rel)}
    vocab = {}
    for rel, words in files.items():
        for w in words:
            vocab.setdefault(w, []).append(rel)
    keys = sorted(vocab)
    hits = {}
    for c in cue:
        matched, i = set(), bisect.bisect_left(keys, c)
        while i < len(keys) and keys[i].startswith(c):
            matched.update(vocab[keys[i]])
            i += 1
        hits[c] = matched
    n = len(files)
    if n < MIN_FILES:
        return [], {}
    rarity = {c: math.log((n + 1) / (len(hits[c]) + 1)) for c in cue}
    # The thresholds were tuned on a den of about a thousand files, and a small den cannot
    # reach them. So in a small den an ordinary word counts as rare only when it is in a
    # single file, and a name when it is in at most two.
    single = math.log((n + 1) / 2)
    double = math.log((n + 1) / 3)
    strong_level, rare_level = min(3.0, single), min(5.0, single)
    name_level, count_level = min(4.5, double), min(2.5, double)

    per_file = {}
    for c, matched in hits.items():
        for rel in matched:
            per_file.setdefault(rel, []).append(c)
    ranked = []
    for rel, cues in per_file.items():
        rarest = max(cues, key=lambda c: rarity[c])
        strong = [c for c in cues if rarity[c] >= strong_level]
        names = [c for c in cues if cue[c] and rarity[c] >= name_level]
        if len(strong) >= 3 or (len(strong) >= 2 and rarity[rarest] >= rare_level) or names:
            try:
                kib = os.path.getsize(os.path.join(cfg['den'], rel)) / 1024
            except OSError:
                kib = 0
            score = sum(rarity[c] for c in cues if rarity[c] >= count_level) / math.log2(2 + kib / 100)
            ranked.append((score, rel, cues, rarest))
    ranked.sort(key=lambda r: (-r[0], r[1]))
    results = []
    for score, rel, cues, rarest in ranked[:limit or int(rc['max_files'])]:
        pattern = re.compile(r'(?<![^\W_])' + re.escape(rarest), re.IGNORECASE)
        line = ''
        try:
            with open(os.path.join(cfg['den'], rel), encoding='utf-8', errors='ignore') as f:
                for row in f:
                    if pattern.search(row):
                        line = row.strip()
                        break
        except OSError:
            pass
        results.append((score, rel, sorted(cues, key=lambda c: -rarity[c]), line[:140]))
    return results, rarity


def hook(cfg, stdin=None):
    rc = cfg['recall']
    home = os.path.join(cfg['state_dir'], 'recall')
    if os.path.exists(os.path.join(home, 'OFF')) or not cfg['den']:
        return ''
    try:
        data = json.load(stdin or sys.stdin)
    except (ValueError, OSError):
        return ''
    message = data.get('prompt') or ''
    # notifications and scheduled wake-ups are not the human's words
    if 'SYSTEM NOTIFICATION' in message or '<task-notification>' in message:
        return ''
    skip_prefixes = tuple(cfg.get('skip_prefixes') or ())
    if skip_prefixes and message.lstrip().startswith(skip_prefixes):
        return ''
    message = SYSTEM_TAGS.sub(' ', message).strip()
    if len(message) < int(rc.get('min_message_chars', 25)) or message.startswith(('[', '<')):
        return ''
    now = datetime.datetime.now(config.timezone(cfg))
    globs = [g.replace('{today}', now.strftime('%Y-%m-%d')) for g in rc.get('skip_globs') or ()]
    globs = [now.strftime(g) if '%' in g else g for g in globs]   # other date formats, e.g. %-d.%-m
    results, rarity = search(message, cfg, skip=lambda rel: any(fnmatch.fnmatch(rel, g) for g in globs))
    try:
        config.private_dir(home)
        fd = os.open(os.path.join(home, 'log.jsonl'), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, 'a', encoding='utf-8') as f:
            f.write(json.dumps({'time': datetime.datetime.now().isoformat(timespec='seconds'),
                                'cues': sorted(rarity, key=rarity.get, reverse=True)[:8],
                                'files': [r[1] for r in results]}, ensure_ascii=False) + '\n')
    except OSError:
        pass
    if not results:
        return ''
    lines = [rc['header']]
    for _, rel, cues, line in results:
        lines.append(f'- {rel} ({", ".join(cues[:4])}): {line}')
    return '\n'.join(lines)


def main(args):
    cfg = config.load()
    if '--hook' in args:
        try:
            out = hook(cfg)
            if out:
                print(out)
        except Exception:
            pass   # a hook must never fail
        return 0
    text = ' '.join(a for a in args if not a.startswith('--'))
    results, rarity = search(text, cfg, 8 if '--all' in args else None)
    if '--all' in args:
        print('cues:', ', '.join(f'{c} {rarity[c]:.1f}' for c in sorted(rarity, key=rarity.get, reverse=True)))
    if not results:
        print('Recall: no matches.')
    for score, rel, cues, line in results:
        print(f'- {rel} ({score:.1f}; {", ".join(cues)}): {line}')
    return 0
