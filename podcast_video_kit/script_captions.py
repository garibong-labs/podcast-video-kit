"""Project reviewed script sentences and display words onto the existing ASR alignment."""
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from itertools import accumulate, groupby
import re

from .episode import _asr_character_spans, _caption_speaker, normalized


# Missing sentences can have incidental matches. Code read aloud can match poorly
# even when spoken. One quarter falls between these two observed coverage groups.
UNSPOKEN_SENTENCE_COVERAGE = .25
SENTENCE_BREAK = re.compile(r'(?<=[.!?])\s+')
DISPLAY_WORD = re.compile(r'\S+')
# Syllables and jamo (including compatibility, extended and halfwidth forms).
HANGUL = re.compile(r'[\u1100-\u11ff\u3130-\u318f\ua960-\ua97f\uac00-\ud7a3\ud7b0-\ud7ff\uffa0-\uffdc]')
CODE_SYMBOLS = frozenset(':=+-*/<>()[]{}_.')


@dataclass
class DisplayWord:
    text: str
    separator: str
    speaker: str
    start: float | None
    end: float | None
    sentence_end: bool = False


@dataclass
class SentencePlan:
    sentences: list[dict]
    interpolated: list[dict]
    words: list[DisplayWord]
    extras: list[DisplayWord]


def sentence_ranges(text):
    start = 0
    for boundary in SENTENCE_BREAK.finditer(text):
        yield start, boundary.start()
        start = boundary.end()
    if start < len(text):
        yield start, len(text)


def _interpolate(words, sentence, left, right):
    """Evenly divide the gap between timed neighbours, pinning open ends to the only neighbour."""
    aligned = [w.start is not None for w in words]
    changed = set()
    i = 0
    while i < len(words):
        if words[i].start is not None:
            i += 1
            continue
        j = i + 1
        while j < len(words) and words[j].start is None:
            j += 1
        start = words[i-1].end if i else left
        end = words[j].start if j < len(words) else right
        lo, hi = i, j
        if end <= start:
            # No time is left between the neighbours (typically trailing words
            # with no later timed neighbour). Share the adjacent timed word's
            # span so that every displayed word, and so every cue, lasts.
            if i:
                lo, start = i-1, words[i-1].start
            elif j < len(words):
                hi, end = j+1, words[j].end
        for k in range(lo, hi):
            word = words[k]
            word.start = start + (end-start)*(k-lo)/(hi-lo)
            word.end = end if k+1 == hi else start + (end-start)*(k-lo+1)/(hi-lo)
            changed.add(k)
        i = j
    # A timed word can be shared by both edges; report each word once, with its final interval.
    return [dict(turn=sentence['turn'], sentence=sentence['index'], word=k+1, text=words[k].text,
                 start=words[k].start, end=words[k].end, **({'shared': True} if aligned[k] else {}))
            for k in sorted(changed)]


def sentence_plan(turns, words, match_data):
    """Use the same normalized character matches and final repaired word times as shot anchors."""
    parts, asr_parts, matches = match_data
    times = _asr_character_spans(words, asr_parts)
    token_at = [i for i, part in enumerate(asr_parts) for _ in part]
    matched_tokens = {token_at[audio] for audio in matches.values()}
    replacements = set()

    def adjacent_edge(token, direction, boundary, missing_chars):
        # An unmatched prefix/suffix can be spoken as several ASR tokens. Stop
        # at another alignment anchor, an already attributed token, or a pause.
        neighbour = token + direction
        for _ in range(missing_chars):
            if not 0 <= neighbour < len(words) or neighbour in matched_tokens or neighbour in replacements:
                break
            before, after = sorted((token, neighbour))
            if words[before][2].rstrip().endswith(('.', '!', '?')) and words[after][2][:1].isspace():
                break
            a, b, _ = words[neighbour]
            gap = a - words[token][1] if direction > 0 else words[token][0] - b
            if gap > .6:
                break
            replacements.add(neighbour)
            boundary = b if direction > 0 else a
            token = neighbour
            neighbour += direction
        return boundary

    sentences, display, interpolated = [], [], []
    cursor = 0
    for n, (turn, part) in enumerate(zip(turns, parts), 1):
        pos = cursor
        for index, (lo, hi) in enumerate(sentence_ranges(turn['text']), 1):
            text = turn['text'][lo:hi]
            tokens = []
            first_char = pos
            char_hits = []
            previous = 0
            for token in DISPLAY_WORD.finditer(text):
                size = len(normalized(token[0]))
                hits = [(k, matches[k]) for k in range(pos, pos+size) if k in matches]
                pos += size
                char_hits.extend((k, token_at[audio]) for k, audio in hits)
                start = times[hits[0][1]][0] if hits else None
                end = times[hits[-1][1]][1] if hits else None
                separator = text[previous:token.start()] if tokens else ' '
                tokens.append(DisplayWord(token[0], separator, turn['speaker'], start, end))
                previous = token.end()
            length = pos - first_char
            coverage = len(char_hits) / length if length else 0.
            spoken = coverage >= UNSPOKEN_SENTENCE_COVERAGE
            timed = [w for w in tokens if w.start is not None]
            sentence = dict(turn=n, index=index, text=text, raw_start=lo, raw_end=hi,
                            coverage=coverage, spoken=spoken, start=timed[0].start if spoken else None,
                            end=timed[-1].end if spoken else None)
            sentences.append(sentence)
            if spoken:
                left, right = sentence['start'], sentence['end']
                if char_hits[0][0] > first_char:
                    left = adjacent_edge(char_hits[0][1], -1, left, char_hits[0][0]-first_char)
                if char_hits[-1][0] < pos-1:
                    right = adjacent_edge(char_hits[-1][1], 1, right, pos-1-char_hits[-1][0])
                interpolated.extend(_interpolate(tokens, sentence, left, right))
                sentence['start'], sentence['end'] = tokens[0].start, tokens[-1].end
                tokens[-1].sentence_end = True
                display.extend(tokens)
        cursor += len(part)
    # Gaps between timed words still belong to their spoken sentence.
    spoken = [s for s in sentences if s['spoken']]
    ends = [s['end'] for s in spoken]
    extras = []
    for token, (start, end, _) in enumerate(words):
        if token in replacements:
            continue
        i = bisect_right(ends, start)
        if i < len(spoken) and spoken[i]['start'] < end:
            continue
        extras.append(_asr_word(words, token, ''))
    ordered = sorted([*display, *extras], key=lambda w: (w.start, w.end))
    return SentencePlan(sentences, interpolated, ordered, extras)


def _asr_word(words, index, speaker):
    start, end, raw = words[index]
    separator = raw[:len(raw)-len(raw.lstrip())]
    if index:
        previous = words[index-1][2]
        separator = previous[len(previous.rstrip()):] + separator
    text = raw.strip()
    boundary = (index+1 == len(words) or raw[-1:].isspace() or words[index+1][2][:1].isspace())
    return DisplayWord(text, separator, speaker, start, end, boundary and text.endswith(('.', '?', '!')))


def asr_captions(turns, words, matches, limit):
    starts = [t['start'] for t in turns]
    display = []
    for i, (a, b, _) in enumerate(words):
        speaker = _caption_speaker(turns, starts, a, b) if matches[i] != 0 else ''
        display.append(_asr_word(words, i, speaker))
    return group_captions(display, limit)


MIN_CUE_CHARS = 6
CUE_GAP = .6


def _bracket_boundaries(words, limit):
    """Mark word boundaries inside brackets, measuring nested spans independently."""
    depth, protected = [0]*(len(words)+1), [0]*(len(words)+1)
    stack = []
    position = 0
    closing = {')': '(', ']': '[', '}': '{'}
    def mark(opening, end):
        _, start, first = opening
        depth[start+1] += 1
        depth[end+1] -= 1
        if position-first+1 <= limit:
            protected[start+1] += 1
            protected[end+1] -= 1

    for i, word in enumerate(words):
        if i and words[i-1].speaker != word.speaker:
            while stack:
                mark(stack.pop(), i-1)
        position += len(word.separator)
        for char in word.text:
            position += 1
            if char in '([{':
                stack.append((char, i, position))
            elif char in closing and stack and stack[-1][0] == closing[char]:
                mark(stack.pop(), i)
    while stack:
        mark(stack.pop(), len(words)-1)
    return list(accumulate(depth)), list(accumulate(protected))


def _code_runs(text):
    """Yield character spans of maximal qualifying runs in one speaker's text."""
    start = None
    for token in DISPLAY_WORD.finditer(text):
        head = HANGUL.split(token[0], maxsplit=1)[0]
        if head:
            if start is None:
                start = token.start()
                qualifies = previous_comma = False
            qualifies = qualifies or previous_comma or not CODE_SYMBOLS.isdisjoint(head)
            previous_comma = head.endswith(',')
            end = token.end()
        elif start is not None:
            if qualifies:
                yield start, end
            start = None
    if start is not None and qualifies:
        yield start, end


def _code_boundaries(words, limit, protected):
    inside = [False] * (len(words) + 1)
    offset = 0
    for _, group in groupby(words, key=lambda w: w.speaker):
        # ASR can split one printed token or supply several in one timed word.
        pieces = [w.separator + w.text for w in group]
        ends = list(accumulate(map(len, pieces)))
        for start, end in _code_runs(''.join(pieces)):
            for index in range(bisect_right(ends, start), bisect_left(ends, end)):
                boundary = offset + index + 1
                inside[boundary] = True
                if end - start <= limit or not words[boundary].separator:
                    protected[boundary] = True
        offset += len(pieces)
    return inside


def group_captions(words, limit):
    """Pack bracketed expressions and code runs as units when they fit."""
    depth, protected = _bracket_boundaries(words, limit)
    in_code = _code_boundaries(words, limit, protected)
    cues = []
    i = 0
    while i < len(words):
        first = words[i]
        j, length = i, 0
        best = None
        while j < len(words):
            # Include both ends of an expression even if its spoken duration
            # exceeds the ordinary five-second window or has an internal pause.
            end = j+1
            while protected[end]:
                end += 1
            unit = sum(len(w.text)+len(w.separator) for w in words[j:end])
            length += unit - (len(first.separator) if j == i else 0)
            if j > i:
                timing_limit = words[j].start-words[j-1].end > CUE_GAP or words[end-1].end-first.start > 5
                if (words[j].speaker != first.speaker or length > limit or
                        (timing_limit and not (depth[j] or in_code[j]))):
                    break
            j = end
            last = words[j-1]
            if not depth[j] and last.end > first.start:
                # Prefer leaving runs intact, then sentences, clauses, and the
                # furthest available word boundary at the same priority.
                priority = 2 if last.sentence_end else int(last.text.endswith((',', ';')))
                rank = (not in_code[j], priority, j)
                if best is None or rank > best:
                    best = rank
        stop = best[-1] if best else j
        text = first.text + ''.join(w.separator+w.text for w in words[i+1:stop])
        cue = dict(start=first.start, end=words[stop-1].end, speaker=first.speaker, text=text,
                   _separator=first.separator)
        if depth[stop]:
            cue['forced_break'] = 'bracketed span exceeds cue length limit'
        elif in_code[stop]:
            cue['forced_break'] = 'code run exceeds cue length limit'
        cues.append(cue)
        i = stop
    return _absorb_zero_duration(cues)


def _absorb_zero_duration(cues):
    """A cue without duration cannot be shown or written to SRT; join it to a same-speaker neighbour."""
    def joined(left, right):
        cue = dict(left, text=left['text'] + right['_separator'] + right['text'],
                   start=min(left['start'], right['start']), end=max(left['end'], right['end']))
        if 'forced_break' in right:
            cue['forced_break'] = right['forced_break']
        return cue

    result = []
    for cue in cues:
        if cue['end'] <= cue['start'] and result and result[-1]['speaker'] == cue['speaker']:
            result[-1] = joined(result[-1], cue)
        else:
            result.append(cue)
    merged = []
    for cue in reversed(result):
        if cue['end'] <= cue['start'] and merged and merged[-1]['speaker'] == cue['speaker']:
            merged[-1] = joined(cue, merged[-1])
        else:
            merged.append(cue)
    return merged[::-1]


def merge_short_cues(cues, fits):
    """Merge adjacent timed cues, retaining the original script/ASR separator."""
    result = []
    pending = [c.copy() for c in reversed(cues)]

    def merge(left, right):
        if left['speaker'] != right['speaker']:
            return None, 'different speaker'
        if right['start']-left['end'] > CUE_GAP + 1e-9:
            return None, 'gap exceeds 0.6 seconds'
        text = left['text'] + right['_separator'] + right['text']
        if not fits(text, left['start'], right['end'], left['speaker']):
            return None, 'two-line fit unavailable'
        joined = dict(left, text=text, end=right['end'])
        joined.pop('forced_break', None)
        joined.pop('short_cue_reason', None)
        if 'forced_break' in right:
            joined['forced_break'] = right['forced_break']
        return joined, None

    while pending:
        cue = pending.pop()
        if len(normalized(cue['text'])) < MIN_CUE_CHARS:
            reasons = []
            if result:
                joined, reason = merge(result[-1], cue)
                if joined:
                    result.pop()
                    pending.append(joined)
                    continue
                reasons.append('previous: '+reason)
            if pending:
                joined, reason = merge(cue, pending[-1])
                if joined:
                    pending[-1] = joined
                    continue
                reasons.append('next: '+reason)
            cue['short_cue_reason'] = ', '.join(reasons) or 'only cue'
        result.append(cue)
    for cue in result:
        cue.pop('_separator')
    return result


def turn_listing(turns, sentences):
    marked = [[] for _ in turns]
    for s in sentences:
        if not s['spoken']:
            marked[s['turn']-1].append(s)
    lines = []
    for i, (turn, missing) in enumerate(zip(turns, marked), 1):
        text = turn['text']
        for s in reversed(missing):
            text = text[:s['raw_start']] + '[not in recording: ' + s['text'] + ']' + text[s['raw_end']:]
        start, end = (f'{turn[k]:.6f}' if turn[k] is not None else '-' for k in ('start', 'end'))
        lines.append(f"{i}\t{turn['speaker']}\t{start}\t{end}\t{' '.join(text.splitlines())}\n")
    return ''.join(lines)
