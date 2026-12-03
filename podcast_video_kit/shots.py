"""Shot schemas, phrase resolution, and cumulative presentation states."""
from itertools import accumulate
import json
import re

from .episode import normalized
from .problems import problem
from .snippets import evaluate, format_values, value_ok


def string(v):
    return isinstance(v, str) and bool(v.strip())


def json_data(v):
    try:
        json.dumps(v, allow_nan=False)
    except ValueError:
        return False
    return True


def positive(v):
    return type(v) is int and v > 0


def count(v):
    return type(v) is int and v >= 0


def array(test, size=None):
    return lambda v: isinstance(v, list) and (size is None or len(v) == size) and all(map(test, v))


strings = array(string)
numbers = array(positive)
def flag(v):
    return type(v) is bool


# Required fields, optional fields and step actions respectively.
SCHEMAS = {
    'hosts': ({}, {}, {}),
    'code': ({'snippet': string}, {'caption': string},
             {'highlight': numbers, 'token': string, 'reveal_caption': flag}),
    'code_compare': ({'left': string, 'right': string}, {'titles': array(string, 2)},
                     {'mark_diff': flag, 'mark_same': flag}),
    'trace': ({'snippet': string, 'input': string}, {},
              {'reveal_output': flag, 'fold_step': count, 'swap_snippet': string,
               'display': string, 'display_note': string}),
    'values': ({'name': string, 'data': string}, {}, {}),
    'chapter': ({'label': string, 'title': string, 'subtitle': string}, {}, {}),
    'question': ({'number': positive, 'text': string}, {}, {'related': numbers}),
    'definition': ({'term': string, 'text': string}, {}, {'note': string, 'examples': strings}),
    'bullets': ({'title': string, 'items': strings}, {}, {'show': count}),
    'table': ({'columns': strings, 'rows': array(strings)}, {}, {}),
}
TEXT_CARDS = {'chapter', 'question', 'definition', 'bullets', 'table'}


def fields(obj, name, required, optional, issues, where):
    if not isinstance(obj, dict):
        issues.append(problem('invalid_field', f'{name} must be an object', **where))
        return False
    for k in sorted(obj.keys() - required.keys() - optional.keys()):
        issues.append(problem('unknown_key', f'Unknown {name} key {k!r}', **where))
    for k, test in (required | optional).items():
        if k in required and k not in obj or k in obj and not test(obj[k]):
            issues.append(problem('invalid_field', f'Missing or invalid {name}.{k}', **where))
    return True


def validate_hosts(cfg, issues):
    voices = ('A', 'B')
    obj = cfg.get('hosts', {})
    required = {'face': lambda v: isinstance(v, dict)} if 'shots' in cfg else {}
    where = {'field': 'hosts'}
    fields(obj, 'hosts', required, dict(face=lambda v: isinstance(v, dict),
           accent=lambda v: isinstance(v, dict), order=lambda v: v in (['A', 'B'], ['B', 'A'])), issues, where)
    if not isinstance(obj, dict):
        return
    face = obj.get('face')
    if isinstance(face, dict):
        def circle(v):
            return (array(lambda n: type(n) in (int, float) and 0 < n < 1, 3)(v)
                    and v[2] <= min(v[0], 1-v[0]) + 1e-12)
        fields(face, 'hosts.face', {s: circle for s in voices}, {}, issues, where)
    accent = obj.get('accent')
    if isinstance(accent, dict):
        color = lambda v: isinstance(v, str) and re.fullmatch(r'#[a-fA-F0-9]{6}', v)
        fields(accent, 'hosts.accent', {}, {s: color for s in voices}, issues, where)


def validate_shots(cfg, issues):
    validate_hosts(cfg, issues)
    snippets, data = cfg.get('snippets', {}), cfg.get('data', {})
    for key, mapping, check in [('snippets', snippets, string), ('data', data, json_data)]:
        if not isinstance(mapping, dict):
            issues.append(problem('invalid_field', f'{key} must be an object'))
        else:
            for name, value in mapping.items():
                if not string(name) or not check(value):
                    issues.append(problem('invalid_field', f'Invalid {key} entry {name!r}'))
    shots = cfg.get('shots', [])
    if not isinstance(shots, list):
        issues.append(problem('invalid_field', 'shots must be an array'))
        return
    obj = lambda v: isinstance(v, dict)
    for i, shot in enumerate(shots, 1):
        where = dict(shot=i)
        if not fields(shot, 'shot', {'from': obj, 'visual': obj}, {'steps': lambda v: isinstance(v, list)}, issues, where):
            continue
        steps = shot.get('steps', [])
        if not isinstance(steps, list):
            steps = []
        visual = shot.get('visual', {})
        kind = visual.get('type') if isinstance(visual, dict) else None
        schema = SCHEMAS.get(kind) if isinstance(kind, str) else None
        if not schema:
            issues.append(problem('invalid_field', 'Unknown or missing visual.type', **where))
        else:
            required, optional, actions = schema
            fields(visual, 'visual', required | {'type': string}, optional, issues, where)
            if kind == 'table' and strings(visual.get('columns')) and array(strings)(visual.get('rows')):
                if any(len(row) != len(visual['columns']) for row in visual['rows']):
                    issues.append(problem('invalid_field', 'Each row needs one cell per column', **where))
        cumulative = {}
        trace_mode = set()
        for j, item in enumerate([shot, *steps]):
            context = dict(where, step=j)
            if j and schema:
                fields(item, 'step', {'at': obj}, actions, issues, context)
                if isinstance(item, dict) and not (item.keys() & actions.keys()):
                    issues.append(problem('invalid_field', 'Step needs an action for its visual type', **context))
            if not isinstance(item, dict):
                continue
            anchor = item.get('at' if j else 'from')
            fields(anchor, 'anchor', {'turn': positive}, {'phrase': string}, issues, context)
            source = item if j else visual
            if not isinstance(source, dict):
                continue
            for key in ('swap_snippet',) if j else ('left', 'right', 'snippet', 'data', 'input'):
                library = data if key in ('input', 'data') else snippets
                name = source.get(key)
                if not string(name):
                    continue
                if not isinstance(library, dict) or name not in library:
                    issues.append(problem('unknown_reference', f'{key} references unknown name {name!r}', **context))
                elif key in ('input', 'data') and not value_ok(library[name]):
                    issues.append(problem('invalid_field', f'{key} {name!r} needs numbers or strings for boxes', **context))
                elif key in ('left', 'right', 'snippet', 'swap_snippet') and not string(library[name]):
                    issues.append(problem('invalid_field', f'{key} {name!r} needs source text', **context))
            if j:
                if kind == 'trace':
                    modes = trace_mode | (item.keys() & {'fold_step', 'reveal_output'})
                    if len(modes) > 1:
                        issues.append(problem('invalid_field', 'Use only one of fold_step and reveal_output in a shot',
                                              **context))
                    else:
                        trace_mode = modes
                cumulative.update(item)
            if 'display' in item and not string(cumulative.get('display_note')):
                issues.append(problem('invalid_field', 'display requires a display_note', **context))
            if j and kind == 'bullets' and count(item.get('show')) and strings(visual.get('items')):
                if item['show'] > len(visual['items']):
                    issues.append(problem('invalid_field', 'show exceeds item count', **context))
            if j and schema and kind == 'code' and numbers(item.get('highlight')) and isinstance(snippets, dict):
                source_text = snippets.get(visual.get('snippet')) if string(visual.get('snippet')) else None
                if string(source_text) and any(n > len(source_text.splitlines()) for n in item['highlight']):
                    issues.append(problem('invalid_field', 'highlight exceeds snippet line count', **context))


def inspectable_config(cfg, issues):
    """Keep valid anchors and visuals available after independent schema failures.

    A placeholder only supports diagnostics. The CLI always rejects this run.
    Keep the original positions so every message points into the input JSON.
    """
    cfg = cfg.copy()
    invalid = {(p.get('shot'), p.get('step')) for p in issues if p['code'] != 'unknown_key'}
    for key in ('snippets', 'data'):
        if not isinstance(cfg.get(key), dict):
            cfg[key] = {}
    shots = []
    raw = cfg.get('shots')
    for i, shot in enumerate(raw if isinstance(raw, list) else [], 1):
        shot = shot if isinstance(shot, dict) else {}
        visual = shot.get('visual')
        if not isinstance(visual, dict) or (i, None) in invalid or (i, 0) in invalid:
            visual = {'type': 'hosts'}
        steps = shot.get('steps')
        cleaned = []
        for j, step in enumerate(steps if isinstance(steps, list) else [], 1):
            step = step if isinstance(step, dict) else {}
            if (i, j) in invalid or visual['type'] == 'hosts':
                step = {'at': step.get('at')}
            cleaned.append(step)
        shots.append({'from': shot.get('from'), 'visual': visual, 'steps': cleaned})
    cfg['shots'] = shots
    return cfg


def resolve_shots(shots, turns, times, issues, unspoken=()):
    offsets = list(accumulate((len(normalized(t['text'])) for t in turns), initial=0))
    omitted = {}
    if unspoken:
        # A phrase spanning an omission can still use its spoken portion.
        # Discard incidental audio hits inside the omitted text for every anchor.
        times = times.copy()
        for s in unspoken:
            n, lo, hi = s['turn'], s['raw_start'], s['raw_end']
            omitted.setdefault(n, []).append((lo, hi))
            base = offsets[n-1] + len(normalized(turns[n-1]['text'][:lo]))
            length = len(normalized(s['text']))
            times[base:base+length] = [None]*length
    last_turn, last_offset, last_time = 0, 0, 0
    result = []
    for i, shot in enumerate(shots, 1):
        row = dict(shot=i, visual=shot['visual'], steps=[])
        for j, item in enumerate([shot, *shot.get('steps', [])]):
            key = 'from' if j == 0 else 'at'
            anchor = item[key]
            if not isinstance(anchor, dict) or not positive(anchor.get('turn')):
                continue
            n = anchor['turn']
            phrase = anchor.get('phrase')
            if phrase is not None and not string(phrase):
                continue
            where = dict(shot=i, step=j, turn=n)
            if phrase is not None:
                where['phrase'] = phrase
            if n > len(turns):
                issues.append(problem('anchor_not_found', f'Turn {n} is outside the script', **where))
                continue
            turn = turns[n-1]
            pos, time = 0, turn['start']
            if phrase is not None:
                text = turn['text']
                pos = text.find(phrase, last_offset if n == last_turn else 0)
                if pos < 0:
                    code = 'anchor_order' if phrase in text else 'anchor_not_found'
                    issues.append(problem(code, f'Cannot place {phrase!r} in turn {n}', **where))
                    continue
                if any(lo <= pos and pos+len(phrase) <= hi for lo, hi in omitted.get(n, ())):
                    issues.append(problem('anchor_in_unspoken_sentence',
                                          f'The sentence containing {phrase!r} is not in the recording', **where))
                    continue
                start = offsets[n-1] + len(normalized(text[:pos]))
                span = times[start:min(offsets[n], start + len(normalized(phrase)))]
                time = next((t for t in span if t is not None), None)
                if time is None:
                    issues.append(problem('anchor_unmatched_audio', f'No aligned audio for {phrase!r}', **where))
                    continue
            if time is None:
                issues.append(problem('anchor_unmatched_audio', f'Turn {n} has no recorded start', **where))
                continue
            if time < last_time or n < last_turn:
                issues.append(problem('anchor_order', 'Anchor precedes previous anchor', time=time, **where))
                continue
            last_turn, last_offset, last_time = n, pos, time
            timed = {k: v for k, v in where.items() if k in ('turn', 'phrase')} | {'time': time}
            if j:
                row['steps'].append(dict(item, at=timed, step=j))
            else:
                row['from'] = timed
            row['end'] = turn['end']
        if 'from' in row:
            if result:
                result[-1]['end'] = row['from']['time']
            result.append(row)
    return result


def _trace_fold(records, inputs):
    if len(records) != 1:
        raise ValueError('fold_step needs exactly one reduce call')
    record = records[0]
    if record.get('displayable') is False:
        raise ValueError('reduce values are not displayable')
    if record['items'] != inputs:
        raise ValueError('fold_step needs reduce over the trace input')
    return record


def evaluate_shots(cfg, issues, folds=None):
    outputs, errors, records = {}, {}, {}
    unresolved = {(p.get('shot'), p.get('step')) for p in issues if p['code'].startswith('anchor_')}
    for i, shot in enumerate(cfg['shots'], 1):
        visual = shot['visual']
        if visual['type'] != 'trace':
            continue
        actions = {}
        for j, item in enumerate([{}, *shot.get('steps', [])]):
            state = actions | item
            # Diagnose this anchor even if it failed, but only resolved steps reach the screen.
            if (i, j) not in unresolved:
                actions = state
            name = state.get('swap_snippet', visual['snippet'])
            spec = state.get('display')
            fold_step = state.get('fold_step')
            anchor = item.get('at') or shot['from']
            where = dict(shot=i, step=j)
            if isinstance(anchor, dict):
                where.update((k, anchor[k]) for k in ('turn', 'phrase', 'time') if k in anchor)
            try:
                if name not in outputs and name not in errors:
                    try:
                        records[name] = []
                        outputs[name] = evaluate(cfg.get('snippets', {})[name], cfg.get('data', {}), folds=records[name])
                    except ValueError as exc:
                        errors[name] = str(exc)
                if name in errors:
                    raise ValueError(errors[name])
                if fold_step is None:
                    value = outputs[name]
                    format_values(value if isinstance(value, list) else [value], spec)
                else:
                    record = _trace_fold(records[name], cfg['data'][visual['input']])
                    if folds is not None:
                        folds[name] = record
                    if not count(fold_step) or fold_step >= len(record['accumulators']):
                        issues.append(problem('invalid_field', 'fold_step is outside the accumulator chain', **where))
                        continue
                    if spec is not None and not string(state.get('display_note')):
                        issues.append(problem('invalid_field', 'display requires a display_note', **where))
                        continue
                    format_values(record['accumulators'], spec)
            except ValueError as exc:
                issues.append(problem('snippet_error', f'{name}: {exc}', **where))
    return outputs


def locate_problems(issues, shots):
    """Enrich diagnostics with the original anchor and time whenever resolution succeeded."""
    anchors = {}
    for shot in shots:
        i = shot['shot']
        anchors[i, 0] = shot['from']
        for step in shot['steps']:
            anchors[i, step['step']] = step['at']
    for issue in issues:
        if 'shot' in issue:
            anchor = anchors.get((issue['shot'], issue.get('step', 0)), {})
            for key, value in anchor.items():
                issue.setdefault(key, value)


def states(shots, duration):
    """Positive half-open intervals in playback order, including uncovered host views."""
    rows = []

    def add(anchor, end, visual, i, j, actions):
        if anchor['time'] < end:
            rows.append(dict(start=anchor['time'], end=end, visual=visual, actions=actions,
                             shot=i, step=j, anchor=anchor))
    cursor = 0
    for i, shot in enumerate(shots, 1):
        add({'time': cursor}, shot['from']['time'], {'type': 'hosts'}, 0, 0, {})
        i = shot.get('shot', i)
        anchor, actions, applied = shot['from'], {}, 0
        for j, step in enumerate(shot['steps'], 1):
            add(anchor, step['at']['time'], shot['visual'], i, applied, actions)
            anchor, applied = step['at'], step.get('step', j)
            actions = actions | {k: v for k, v in step.items() if k not in ('at', 'step')}
        add(anchor, shot['end'], shot['visual'], i, applied, actions)
        cursor = shot['end']
    add({'time': cursor}, duration, {'type': 'hosts'}, 0, 0, {})
    return rows
