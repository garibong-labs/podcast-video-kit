"""Read and validate the local episode manifest before using any media inputs."""
from __future__ import annotations

from argparse import Namespace
from decimal import Decimal, InvalidOperation
from fractions import Fraction
import json
from pathlib import Path
import re


_REQUIRED_PATHS = ('script', 'narration', 'portrait_a', 'portrait_b', 'output')
_OPTIONAL_PATHS = ('words_json', 'whisper_model', 'font', 'code_font', 'studio_wide')
_PRESENTATION = ('title', 'scenes', 'mouth_motion', 'mouth_frames', 'mouth_frame_fit', 'shots', 'snippets', 'data',
                 'hosts')
_KEYS = frozenset(_REQUIRED_PATHS + _OPTIONAL_PATHS + _PRESENTATION + (
    'section', 'language', 'timing_mode', 'preview', 'preview_start', 'plan_only', 'preview_turns', 'storyboard', 'show', 'caption_text',
))


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'Duplicate key in episode config: {key!r}')
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError(f'Invalid JSON number in episode config: {value}')


def _decimal(value):
    try:
        return Decimal(value)
    except InvalidOperation as exc:
        raise ValueError('JSON number is out of range in episode config') from exc


def _seconds(config, key, *, minimum, maximum, allow_zero=False):
    value = config[key]
    # Check bounds before converting integers to floats or fractions.
    if (type(value) not in (int, Decimal) or not minimum <= value <= maximum
            or (not allow_zero and value == 0)):
        constraint = f'between {minimum} and {maximum}' if allow_zero else f'greater than 0 and up to {maximum}'
        raise ValueError(f'{key} must be a number of seconds {constraint}')
    if not value:
        return Fraction(0)
    if isinstance(value, Decimal) and value.adjusted() < -12:
        # Positive sub-picosecond lengths still select one frame; offsets round to frame zero.
        return Fraction(0 if allow_zero else 1, 10**12)
    return Fraction(value)


def _presentation(value):
    # Presentation keeps the same numeric types as the renderer's former JSON loader.
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, list):
        return [_presentation(item) for item in value]
    if isinstance(value, dict):
        return {key: _presentation(item) for key, item in value.items()}
    return value


def _path(value, key):
    if not isinstance(value, str) or not value.strip() or '\0' in value:
        raise ValueError(f'{key} must be a nonempty path string')
    try:
        return Path(value).expanduser()
    except RuntimeError as exc:
        raise ValueError(f'Cannot expand the home directory in {key}') from exc


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=_object,
                      parse_float=_decimal, parse_constant=_invalid_constant)


def load_config(path: Path, *, diagnostics=None):
    """Return validated run settings and presentation settings separately."""
    path = _path(str(path), 'config').absolute()
    from .problems import Problems, problem
    from .shots import positive, validate_shots

    data = read_json(path)
    if not isinstance(data, dict):
        raise ValueError('Episode config must be a JSON object')
    issues = []
    paths = {}
    origins = {}
    if 'show' in data:
        allowed = {'portrait_a', 'portrait_b', 'mouth_motion', 'mouth_frames', 'mouth_frame_fit', 'hosts', 'studio_wide',
                   'font', 'code_font', 'section', 'language'}
        try:
            show_path = path.parent / _path(data['show'], 'show')
            show = read_json(show_path)
            if not isinstance(show, dict):
                raise ValueError('Show config must be a JSON object')
            for key in show:
                if key not in allowed:
                    issues.append(problem('unknown_key', f'Unknown show key {key!r}'))
                elif key in data:
                    issues.append(problem('show_conflict', f'{key} appears in both show and episode'))
                else:
                    data[key] = show[key]
                    origins[key] = show_path.parent
        except (OSError, ValueError) as exc:
            issues.append(problem('invalid_show', exc))
    for key in sorted(data.keys() - _KEYS):
        issues.append(problem('unknown_key', f'Unknown episode config keys: {key!r}'))
    for key in _REQUIRED_PATHS + _OPTIONAL_PATHS:
        paths[key] = None
        if key in data:
            try:
                paths[key] = origins.get(key, path.parent) / _path(data[key], key)
            except ValueError as exc:
                issues.append(problem('invalid_path', exc))
        elif key in _REQUIRED_PATHS:
            issues.append(problem('missing_key', f'Missing episode config keys: {key}'))
    def require(condition, message):
        if not condition:
            issues.append(problem('invalid_setting', message))

    require(('words_json' in data) != ('whisper_model' in data),
            'Set exactly one of words_json or whisper_model in the episode config')
    section = data.get('section', '7. 팟캐스트 대본')
    require(isinstance(section, str) and section.strip(), 'section must be a nonempty heading string')
    language = data.get('language')
    if 'language' in data:
        require(isinstance(language, str) and re.fullmatch('[A-Za-z]{2,3}', language),
                'language must be a language code, e.g. ko or en')
    timing_mode = data.get('timing_mode', 'repair')
    require(timing_mode in ('repair', 'strict'), 'timing_mode must be "repair" or "strict"')

    caption_text = data.get('caption_text', 'script' if 'shots' in data else 'asr')
    require(caption_text in ('script', 'asr'), 'caption_text must be "script" or "asr"')
    plan_only = data.get('plan_only', False)
    storyboard = data.get('storyboard', False)
    require(type(plan_only) is bool, 'plan_only must be true or false')
    require(type(storyboard) is bool, 'storyboard must be true or false')
    preview_turns = data.get('preview_turns')
    if 'preview_turns' in data:
        require(isinstance(preview_turns, list) and len(preview_turns) == 2
                and all(map(positive, preview_turns)) and preview_turns[0] <= preview_turns[1],
                'preview_turns must be an inclusive pair of increasing turn numbers')
        require(not {'preview', 'preview_start'}.intersection(data),
                'preview_turns conflicts with preview and preview_start')
    require(not (plan_only and ('preview' in data or 'preview_turns' in data)),
            'plan_only and preview cannot both be set')
    require(not storyboard or ('shots' in data and not plan_only and
            not {'preview', 'preview_start'}.intersection(data)),
            'storyboard requires shots and conflicts with plan_only, preview and preview_start')
    require('preview_start' not in data or 'preview' in data, 'preview_start requires preview')
    seconds = dict(preview=None, preview_start=Fraction(0))
    for key, maximum in [('preview', 900), ('preview_start', 7200)]:
        if key in data:
            try:
                seconds[key] = _seconds(data, key, minimum=0, maximum=maximum, allow_zero=key == 'preview_start')
            except ValueError as exc:
                issues.append(problem('invalid_setting', exc))

    require('shots' not in data or 'scenes' not in data, 'shots and scenes are mutually exclusive')
    require('title' not in data or isinstance(data['title'], str), 'title must be a string')
    if 'scenes' in data:
        require(isinstance(data['scenes'], list) and all(isinstance(s, dict) for s in data['scenes']),
                'scenes must be an array of objects')
    cfg = {key: _presentation(data[key]) for key in _PRESENTATION if key in data}
    fatal_settings = any(p['code'] != 'unknown_key' for p in issues)
    validate_shots(cfg, issues)
    if 'mouth_motion' in cfg:
        from .mouth import parse_mouth_motion
        try:
            parse_mouth_motion(cfg['mouth_motion'])
        except ValueError as exc:
            issues.append(problem('invalid_field', exc, field='mouth_motion'))
    if 'mouth_frames' in cfg:
        from .mouth import POSE_COUNT
        frames = cfg['mouth_frames']
        try:
            if not isinstance(frames, dict) or not frames or frames.keys() - {'A', 'B'}:
                raise ValueError('mouth_frames must map A and/or B to frame paths')
            for voice, files in frames.items():
                if not isinstance(files, list) or len(files) != POSE_COUNT:
                    raise ValueError(f'mouth_frames.{voice} needs exactly four frame paths')
                if not isinstance(cfg.get('mouth_motion'), dict) or voice not in cfg['mouth_motion']:
                    raise ValueError(f'mouth_frames.{voice} requires mouth_motion.{voice}')
                frames[voice] = [origins.get('mouth_frames', path.parent) /
                                 _path(name, f'mouth_frames.{voice}[{i}]') for i, name in enumerate(files)]
        except ValueError as exc:
            issues.append(problem('invalid_field', exc, field='mouth_frames'))
    if 'mouth_frame_fit' in cfg:
        from .mouth import parse_mouth_frame_fit
        try:
            frames = cfg.get('mouth_frames')
            for voice in parse_mouth_frame_fit(cfg['mouth_frame_fit']):
                if not isinstance(frames, dict) or voice not in frames:
                    raise ValueError(f'mouth_frame_fit.{voice} requires mouth_frames.{voice}')
        except ValueError as exc:
            issues.append(problem('invalid_field', exc, field='mouth_frame_fit'))
    args = Namespace(**paths, **seconds, section=section, language=language, repair_zero_duration=timing_mode == 'repair',
                     caption_text=caption_text, plan_only=plan_only, storyboard=storyboard, preview_turns=preview_turns)
    if issues and diagnostics is not None and 'shots' in cfg and not fatal_settings:
        # Continue checking independent anchors and visuals using valid fields only.
        from .shots import inspectable_config
        # Placeholder visuals can still have checkable values in the authored shot.
        args.authored_config = cfg
        cfg = inspectable_config(cfg, issues)
        diagnostics.extend(issues)
    elif issues:
        raise Problems(issues, paths['output'] if 'shots' in data or 'show' in data else None)
    return args, cfg
