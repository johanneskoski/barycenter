"""Reading Claude Code transcripts: who said what, and when.

A transcript line is one JSON object. Most lines are tool calls and their results.
This module finds the two voices in it:

- The human's own words: user lines that are not tool results, meta lines or the
  compaction summary, plus messages sent while Claude was still working. Those are
  stored as attachments of type queued_command, not as user lines, and older tools
  missed them.
- Claude's messages: every SendUserMessage, and the last text before a turn ended.
  Text written just before a tool call is commentary on the way, not a message.
"""
import datetime
import json
import re

SYSTEM_TAGS = re.compile(r'<(system-reminder|task-notification|artifact-view-context)[^>]*>.*?</\1>', re.S)
# Lines Claude Code itself writes into the user's turn, such as slash commands and their output.
# A human message that merely starts with "<" (like "<3") is still the human's.
MACHINE_TAG = re.compile(r'<(command-[\w-]+|local-command-[\w-]+|bash-[\w-]+|task-notification|system-reminder'
                         r'|user-memory[\w-]*|persisted-output|artifact-view-context)[\s>/]')
INTERRUPTED = '[Request interrupted by user]'
IMAGE_MARK = re.compile(r'\[(\d+) images?\]$')


def u16(text):
    """Length as Claude Code counts it. JavaScript counts an emoji as two units, Python as one."""
    return len(text.encode('utf-16-le')) // 2


def when(obj, tz):
    stamp = obj.get('timestamp')
    if not stamp:
        return None
    try:
        return datetime.datetime.fromisoformat(stamp.replace('Z', '+00:00')).astimezone(tz)
    except ValueError:
        return None


def _texts(content):
    if isinstance(content, str):
        return [content]
    return [b.get('text', '') for b in content or [] if isinstance(b, dict) and b.get('type') == 'text']


def _images(content):
    return sum(1 for b in (content if isinstance(content, list) else [])
               if isinstance(b, dict) and b.get('type') == 'image')


def human_text(obj, skip_prefixes=()):
    """The human's own message in this line, or None."""
    attachment = obj.get('attachment') or {}
    if (obj.get('type') == 'attachment' and attachment.get('type') == 'queued_command'
            and (attachment.get('origin') or {}).get('kind') == 'human'):
        content = attachment.get('prompt')
    elif (obj.get('type') != 'user' or obj.get('isMeta') or obj.get('toolUseResult')
          or obj.get('isCompactSummary')):
        return None
    else:
        origin = obj.get('origin')
        # Newer transcripts say who started the turn. Notifications and scheduled tasks are not the human.
        if isinstance(origin, dict) and origin.get('kind') not in (None, 'human'):
            return None
        content = (obj.get('message') or {}).get('content')
    text = '\n'.join(SYSTEM_TAGS.sub('', t or '').strip() for t in _texts(content)).strip()
    images = _images(content)
    if images:
        text = (text + '\n' if text else '') + f'[{images} image{"s" if images > 1 else ""}]'
    if not text or MACHINE_TAG.match(text) or text == INTERRUPTED:
        return None
    if skip_prefixes and text.startswith(tuple(skip_prefixes)):
        return None
    return text


def turn_ended(obj):
    """True when the line shows that Claude's turn stopped: the Stop hook summary or Stop hook feedback."""
    if obj.get('type') == 'system' and obj.get('subtype') == 'stop_hook_summary':
        return True
    if obj.get('type') == 'user' and obj.get('isMeta'):
        text = ' '.join(_texts((obj.get('message') or {}).get('content')))
        return text.lstrip().startswith('Stop hook feedback')
    return False


def parse_lines(lines):
    """JSON objects from raw lines. Broken lines (for example the last one, still being written) are skipped."""
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            yield obj


def messages(objects, tz, skip_prefixes=()):
    """Both voices in time order, without duplicates: a list of (who, time, text).

    who is 'human' or 'claude'. When a human message carries images and the transcript
    knows where they were saved, their paths follow as 'Image: <path>' lines, so Claude
    can look at them again after compaction.
    """
    found, pending = [], None
    image_msg, images_left, seen_paths = None, 0, set()

    def attach_paths(paths):
        nonlocal images_left
        new = [p for p in paths if p and p not in seen_paths][:images_left]
        if image_msg is None or not new:
            return
        seen_paths.update(new)
        images_left -= len(new)
        who, at, text = found[image_msg]
        found[image_msg] = (who, at, text + '\n' + '\n'.join('Image: ' + p for p in new))

    for obj in objects:
        if turn_ended(obj):
            if pending:
                found.append(pending)
                pending = None
            continue
        attachment = obj.get('attachment') or {}
        if obj.get('type') == 'attachment' and attachment.get('type') == 'inlined_image_paths':
            attach_paths(attachment.get('paths') or [])
            continue
        text = human_text(obj, skip_prefixes)
        if text:
            if pending:
                found.append(pending)
                pending = None
            found.append(('human', when(obj, tz), text))
            mark = IMAGE_MARK.search(text)
            image_msg, images_left = (len(found) - 1, int(mark.group(1))) if mark else (None, 0)
            # A message sent mid-turn keeps its saved files inside the attachment.
            saved = (obj.get('savedFiles') or attachment.get('savedFiles') or [])
            attach_paths([s.get('path') for s in saved if isinstance(s, dict)]
                         + list(attachment.get('inlinedImagePaths') or []))
            continue
        if obj.get('type') != 'assistant':
            continue
        for block in (obj.get('message') or {}).get('content') or []:
            if not isinstance(block, dict):
                continue
            if block.get('type') == 'tool_use':
                pending = None   # text before a tool call is commentary, not a message
                if block.get('name') == 'SendUserMessage':
                    message = (block.get('input') or {}).get('message', '')
                    if message.strip():
                        found.append(('claude', when(obj, tz), message.strip()))
            elif block.get('type') == 'text' and (block.get('text') or '').strip():
                pending = ('claude', when(obj, tz), block['text'].strip())
    if pending:
        found.append(pending)

    # The same message can be in the buffer twice (for example in two sessions).
    # Keep one, and keep the copy with more image paths.
    unique, index = [], {}
    for who, at, text in found:
        key = (who, at.isoformat() if at else '', re.sub(r'(\nImage: [^\n]*)+$', '', text))
        if key in index:
            i = index[key]
            if len(text) > len(unique[i][2]):
                unique[i] = (who, at, text)
            continue
        index[key] = len(unique)
        unique.append((who, at, text))
    unique.sort(key=lambda m: m[1].timestamp() if m[1] else 0)
    return unique
