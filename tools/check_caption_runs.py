"""Audit a script-caption run with python -m tools.check_caption_runs OUTPUT."""
import argparse
from bisect import bisect_left, bisect_right
from itertools import accumulate, groupby
import json
from pathlib import Path

from podcast_video_kit.episode import _match_alignment, read_words, srt
from podcast_video_kit.script_captions import _code_runs, sentence_plan


def split_runs(projection, cues):
    """Check every cue against timed code from the reviewed script."""
    spoken = [s for s in projection.sentences if s['spoken']]
    # Only an actual gap between sentences can introduce an ad-lib boundary.
    words = (w for w in projection.words if w.speaker or not any(
        s['start'] < w.end and w.start < s['end'] for s in spoken))
    splits = []
    for speaker, group in groupby(words, key=lambda w: w.speaker):
        if not speaker:
            continue
        passage = list(group)
        pieces = [w.separator + w.text for w in passage]
        ends = list(accumulate(map(len, pieces)))
        text = ''.join(pieces)
        for lo, hi in _code_runs(text):
            first = passage[bisect_right(ends, lo)]
            last = passage[bisect_left(ends, hi)]
            run = text[lo:hi]
            hits = [i for i, c in enumerate(cues, 1)
                    if c['start'] < last.end and first.start < c['end']]
            # A zero-duration interpolated token can belong to either touching cue.
            if first.start == last.end:
                hits = [i for i, c in enumerate(cues, 1)
                        if c['start'] <= first.start <= c['end'] and run in c['text']]
            if len(hits) == 1:
                owner = cues[hits[0] - 1]
                if (owner['speaker'] == first.speaker and run in owner['text']
                        and owner['start'] <= first.start and last.end <= owner['end']):
                    continue
            splits.append(dict(start=first.start, end=last.end, cues=hits))
    return splits


def audit(directory):
    plan = json.loads((directory / 'plan.json').read_text())
    cues = plan['captions']
    if plan['caption_text'] != 'script' or (directory / 'captions.srt').read_text() != srt(cues):
        raise ValueError('Expected an SRT matching the script-caption plan')
    transcript = json.loads((directory / 'words.json').read_text())
    for repair in plan.get('estimated_word_timings', []):
        entry = transcript['segments'][repair['segment']]['words'][repair['word']]
        entry.update(start=repair['start'], end=repair['end'])
    words = read_words(transcript, plan['duration'])
    projection = sentence_plan(plan['turns'], words, _match_alignment(plan['turns'], words))
    spoken = [s for s in projection.sentences if s['spoken']]
    unlabeled = [i for i, c in enumerate(cues, 1) if not c['speaker']]
    interior = [i for i in unlabeled if any(s['start'] < cues[i-1]['end']
                and cues[i-1]['start'] < s['end'] for s in spoken)]
    return dict(unlabeled_cues=unlabeled, unlabeled_inside_sentences=interior,
                split_runs=split_runs(projection, cues))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    result = audit(parser.parse_args().output)
    print(json.dumps(result, indent=2))
    raise SystemExit(bool(result['split_runs'] or result['unlabeled_inside_sentences']))
