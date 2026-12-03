"""Generate a local 2D episode from a script, supplied recording and two portraits."""
from __future__ import annotations

import argparse
from bisect import bisect_left
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory, mkdtemp
import wave
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from .config import load_config
from .problems import Problems, problem
from .script_captions import sentence_plan, turn_listing
from .episode import (_match_alignment, character_start_times, check_script_length, concept_scenes, plan_word_alignment,
                      prepare_word_timings, script, srt)

FPS = 24
SIZE = (1280, 720)
MAC_FONT = Path('/System/Library/Fonts/AppleSDGothicNeo.ttc')


def command(args, capture=False):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE if capture else None).stdout


def json_write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def probe(path, *args):
    return json.loads(command(['ffprobe', '-v', 'error', *args, '-show_streams',
                               '-show_format', '-of', 'json', str(path.absolute())], capture=True))


def duration_wav(path):
    with path.open('rb') as src:
        header = src.read(12)
    if header[:4] not in (b'RIFF', b'RF64') or header[8:] != b'WAVE':
        raise ValueError('Narration must be a local WAV file')
    streams = probe(path, '-f', 'wav')['streams']
    if len(streams) != 1 or streams[0]['codec_type'] != 'audio':
        raise ValueError('Narration WAV must contain one audio stream')
    try:
        stream = streams[0]
        seconds = int(stream['duration_ts']) * Fraction(stream['time_base'])
    except (KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
        raise ValueError('Cannot determine the exact WAV duration from ffprobe') from exc
    if not 0 < seconds <= 7200:
        raise ValueError('Narration must be between 0 and 7200 seconds')
    return seconds


def transcribe(args):
    if args.words_json:
        return args.words_json.read_bytes()
    model = args.whisper_model.resolve(strict=True)
    if not model.is_file() or model.suffix.lower() != '.pt':
        raise ValueError('Use an existing trusted Whisper .pt model; no downloads are attempted')
    # The subprocess emits a raw transcript named after the input WAV. Never
    # place it under the run directory, which may be inside a Git checkout.
    with TemporaryDirectory(prefix='podcast-video-kit-') as tmp:
        wav = str(args.narration.resolve())
        command(['whisper', wav, '--model', str(model), '--task', 'transcribe',
                 '--device', 'cpu', '--fp16', 'False', '--word_timestamps', 'True',
                 '--output_format', 'json', '--output_dir', tmp, '--verbose', 'False',
                 *(['--language', args.language.lower()] if args.language else [])])
        return (Path(tmp) / (Path(wav).stem + '.json')).read_bytes()


def extract_aac_hash(path):
    cmd = ['ffmpeg', '-nostdin', '-v', 'error', '-i', str(path), '-map', '0:a:0',
           '-c:a', 'copy', '-f', 'adts', 'pipe:1']
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:
        value = hashlib.file_digest(proc.stdout, 'sha256').hexdigest()
        if proc.wait() != 0:
            raise subprocess.CalledProcessError(proc.returncode, cmd)
    return value


def verify(video, aac, nframes, audio_seconds):
    data = probe(video, '-count_frames')
    image = next(s for s in data['streams'] if s['codec_type'] == 'video')
    audio = next(s for s in data['streams'] if s['codec_type'] == 'audio')
    seconds = float(audio['duration'])
    if ((image['width'], image['height']) != SIZE or image['r_frame_rate'] != '24/1'
            or int(image['nb_read_frames']) != nframes or abs(seconds-audio_seconds) > .05):
        raise ValueError('Encoded output dimensions, frame count, rate or audio duration mismatch')
    command(['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-i', str(video), '-f', 'null', '-'])
    digest = extract_aac_hash(aac)
    if digest != extract_aac_hash(video):
        raise ValueError('Encoded output AAC does not match the local AAC reference')
    return dict(decode='PASS', frames=nframes, audio_seconds=seconds, aac_sha256=digest,
                width=SIZE[0], height=SIZE[1], fps=FPS)


def _render_window(args, duration, turns=None):
    # Index previews on the same frame grid, so caption and scene boundaries do not drift.
    if getattr(args, 'preview_turns', None):
        first, last = args.preview_turns
        if last > len(turns):
            raise ValueError(f'preview_turns ends after the last turn ({len(turns)})')
        selected = [t for t in turns[first-1:last] if t['start'] is not None]
        if not selected:
            raise ValueError('preview_turns contains no recorded turn')
        start, end = Fraction(str(selected[0]['start'])), Fraction(str(selected[-1]['end']))
        return 0, math.ceil((end-start)*FPS), start, end
    total = math.ceil(duration * FPS)
    first, last = 0, total
    if args.preview:
        requested = Fraction(str(args.preview_start))
        if requested < 0 or requested >= duration:
            raise ValueError('Preview starts outside the recording or at its end')
        first = min(total - 1, round(requested * FPS))
        last = min(total, first + math.ceil(Fraction(str(args.preview)) * FPS))
    offset = Fraction(first, FPS)
    return first, last, offset, min(duration, Fraction(last, FPS))


def _validate_cue_frames(cues, first, last, offset, end, origin=0, issues=None):
    frames = range(first, last)
    window_start, window_end = float(offset), float(end)
    # Renderer.frame samples index / fps with start inclusive and end exclusive.
    for i, cue in enumerate(cues, 1):
        start = max(window_start, cue['start'])
        stop = min(window_end, cue['end'])
        if start >= stop:
            continue
        j = bisect_left(frames, start, key=lambda index: origin + index / FPS)
        if j == len(frames) or origin + frames[j] / FPS >= stop:
            message = (f'Caption cue {i} [{cue["start"]}, {cue["end"]}) seconds '
                       f'has no visible frame at {FPS} fps in this render; '
                       'adjust the word timings or preview bounds')
            if issues is None:
                raise ValueError(message)
            issues.append(problem('caption_no_frame', message, time=start))


def make_video(args, directory, config, turns, cues, scenes, duration, font, unmatched_words, shot_renderer=None):
    first, last, offset, end = _render_window(args, duration, turns)
    preview = bool(args.preview or args.preview_turns)
    origin = float(offset) if args.preview_turns else 0
    if shot_renderer is None:
        _validate_cue_frames(cues, first, last, offset, end, origin)
    import numpy as np
    from .render import Renderer

    start = float(offset)
    length = float(end-offset)
    if shot_renderer is None:
        renderer = Renderer(args.portrait_a, args.portrait_b, font,
                            config.get('title', 'Podcast'), [t for t in turns if t['start'] is not None],
                            cues, scenes, fps=FPS,
                            unmatched_words=unmatched_words, mouth_motion=config.get('mouth_motion'),
                            mouth_frames=config.get('mouth_frames'),
                            mouth_frame_fit=config.get('mouth_frame_fit'),
                            frame_window=range(first, last) if preview else None, time_origin=origin,
                            caption_lines=2 if args.caption_text == 'script' else None)
    audio = directory / 'audio.m4a'
    pcm = directory / 'analysis.wav'
    # Full mode never cuts, stretches, adds silence or resamples the delivery audio deliberately.
    # FFmpeg expects decimal seconds, not exponent notation for short excerpts.
    excerpt = ['-ss', f'{start:.9f}', '-t', f'{length:.9f}'] if preview else []
    for dest, settings in ((audio, ['-c:a', 'aac', '-b:a', '192k']),
                           (pcm, ['-c:a', 'pcm_s16le', '-ar', '24000', '-ac', '1'])):
        command(['ffmpeg', '-nostdin', '-n', '-v', 'error', '-xerror', '-f', 'wav', '-i',
                 str(args.narration.resolve()), *excerpt, '-map', '0:a:0', *settings, str(dest)])
    partial = directory / 'pending.mp4'
    cmd = ['ffmpeg', '-n', '-v', 'error', '-xerror', '-f', 'rawvideo', '-pix_fmt', 'rgb24',
           '-s:v', '1280x720', '-r', str(FPS), '-i', 'pipe:0', '-i', str(audio), '-map', '0:v:0',
           '-map', '1:a:0', '-c:v', 'libx264', '-preset', 'fast', '-crf', '23', '-pix_fmt', 'yuv420p',
           '-c:a', 'copy', '-movflags', '+faststart', str(partial)]
    with wave.open(str(pcm), 'rb') as level, subprocess.Popen(cmd, stdin=subprocess.PIPE) as proc:
        try:
            for i in range(first, last):
                values = np.frombuffer(level.readframes(1000), dtype='<i2').astype(np.float32)/32768
                rms = float(np.sqrt(np.mean(values*values))) if len(values) else 0.0
                frame = shot_renderer.at(origin+i/FPS, rms) if shot_renderer else renderer.frame(i, rms)
                proc.stdin.write(frame.tobytes())
                if (i-first) % (60*FPS) == 0:
                    print(f'Rendering {i-first}/{last-first} frames', flush=True)
            proc.stdin.close()
            if proc.wait() != 0:
                raise subprocess.CalledProcessError(proc.returncode, cmd)
        except BaseException:
            if proc.poll() is None:
                proc.kill()
            raise
    result = verify(partial, audio, last-first, length)
    output = directory / ('preview.mp4' if preview else 'episode.mp4')
    partial.rename(output)
    return dict(result, mode='preview' if preview else 'full', preview_offset=start)


def build(args, cfg):
    shot_mode = 'shots' in cfg
    issues = list(getattr(args, 'diagnostics', []))
    for file in (args.script, args.narration, args.portrait_a, args.portrait_b):
        if not file.is_file():
            issues.append(problem('missing_input', f'Input file not found: {file}'))
    if any(p['code'] == 'missing_input' for p in issues):
        raise Problems(issues)
    turns, notes = script(args.script, args.section)
    check_script_length(turns)
    duration = duration_wav(args.narration)
    if args.preview:
        _render_window(args, duration)
    points, fits = {}, {}
    if 'mouth_motion' in cfg and not shot_mode:
        from .mouth import parse_mouth_frame_fit, parse_mouth_motion
        points = parse_mouth_motion(cfg['mouth_motion'])
        if 'mouth_frame_fit' in cfg:
            fits = parse_mouth_frame_fit(cfg['mouth_frame_fit'])
    font = args.font or Path(os.environ.get('PVK_FONT', str(MAC_FONT)))
    if not args.plan_only and not shot_mode:
        from .render import _read_portrait, load_font

        load_font(font)
        for speaker, portrait in (('A', args.portrait_a), ('B', args.portrait_b)):
            _read_portrait(portrait, points.get(speaker), speaker,
                           (cfg.get('mouth_frames') or {}).get(speaker), fits.get(speaker))
    out = args.output
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    args.created_output = True
    raw = transcribe(args)
    transcript = json.loads(raw.decode('utf-8'))
    if args.whisper_model:
        # Keep the generated cache verbatim so timing errors can be corrected and retried.
        (out / 'words.json').write_bytes(raw)
    prepared = prepare_word_timings(transcript, float(duration), repair=args.repair_zero_duration, frame_rate=FPS)
    if args.words_json:
        (out / 'words.json').write_bytes(raw)
    match_data = _match_alignment(turns, prepared[0])
    from .shot_layout import CUE_LIMIT
    words, estimates, (aligned, weak, coverage, token_matches, cues) = plan_word_alignment(
        turns, transcript, float(duration), prepared, frame_rate=FPS, cue_limit=CUE_LIMIT if shot_mode else 54,
        match_data=match_data, caption_mode=args.caption_text if shot_mode or args.caption_text == 'script' else 'legacy')
    projection = sentence_plan(turns, words, match_data)
    sentences = projection.sentences
    unspoken = [s for s in sentences if not s['spoken']]
    print(f'Unspoken sentences: {len(unspoken)} of {len(sentences)}; see plan.json and turns.txt.', file=sys.stderr)
    (out / 'turns.txt').write_text(turn_listing(aligned, sentences), encoding='utf-8')
    scenes = concept_scenes(cfg, aligned)
    plan = dict(duration=float(duration), script_character_coverage=coverage,
                low_coverage_turns=weak, turns=aligned, unlabeled_paragraphs=notes,
                captions=cues, scenes=scenes, caption_text=args.caption_text, sentences=sentences,
                unspoken_sentences=unspoken, interpolated_words=projection.interpolated if args.caption_text == 'script' else [])
    if shot_mode:
        from .shots import check_script_values, evaluate_shots, locate_problems, resolve_shots, states
        plan['shots'] = resolve_shots(cfg['shots'], aligned, character_start_times(words, match_data), issues, unspoken)
        checks = check_script_values(getattr(args, 'authored_config', cfg), aligned, unspoken, issues)
        if checks is not None:
            plan['script_values'] = checks
        plan['snippet_outputs'] = evaluate_shots(cfg, issues)
        locate_problems(issues, plan['shots'])
        shot_states = states(plan['shots'], float(duration))
    if shot_mode or args.caption_text == 'script':
        from .shot_render import caption_regions, finalize_captions
        regions = caption_regions(shot_states, args.studio_wide) if shot_mode else None
        cues = plan['captions'] = finalize_captions(cues, font, regions)
    if estimates:
        plan['estimated_word_timings'] = estimates
        boundaries = sum(row.get('kind') == 'neighbor_boundary' for row in estimates)
        print(f'Estimated timings for {len(estimates) - boundaries} zero-duration ASR token(s) '
              f'with {boundaries} neighboring boundary adjustment(s); '
              'review estimated_word_timings in plan.json and check playback.', file=sys.stderr)
    json_write(out / 'plan.json', plan)
    zero = [problem('caption_zero_duration',
                    f'Caption {c["text"]!r} at {c["start"]:g}s has no duration; '
                    'check the word timings of its sentence in plan.json', time=c['start'])
            for c in cues if c['end'] <= c['start']]
    if zero:
        raise Problems([*issues, *zero])
    (out / 'captions.srt').write_text(srt(cues), encoding='utf-8')
    print(f'Plan: {len(aligned)} turns, alignment coverage {coverage:.0%}, '
          f'{len(weak)} low-coverage turns, {len(notes)} unlabeled paragraphs. Review plan.json.', flush=True)
    if not args.plan_only:
        unmatched_words = [dict(start=start, end=end)
                           for (start, end, _), count in zip(words, token_matches) if count == 0]
        if args.caption_text == 'script':
            unmatched_words = [dict(start=w.start, end=w.end) for w in projection.extras]
        extra = ()
        if shot_mode:
            from .shot_render import ShotRenderer
            try:
                first, last, offset, end = _render_window(args, duration, aligned)
            except ValueError as exc:
                raise Problems([*issues, problem('invalid_window', exc)]) from exc
            if not args.storyboard:
                _validate_cue_frames(cues, first, last, offset, end, float(offset) if args.preview_turns else 0, issues)
            renderer = ShotRenderer(args, cfg, font, aligned, cues, unmatched_words,
                shot_states, plan['snippet_outputs'], (float(offset), float(end)), issues)
            extra = (renderer,)
            if issues:
                raise Problems(issues)
            if args.storyboard:
                renderer.storyboard(out)
                return
        result = make_video(args, out, cfg, aligned, cues, scenes, duration, font, unmatched_words, *extra)
        json_write(out / 'verification.json', result)
        print(f"Verified {result['mode']}: {result['frames']} frames; see verification.json", flush=True)
    if issues:
        raise Problems(issues)


def write_problems(config, args, exc):
    entries = (exc.entries if isinstance(exc, Problems)
               else [*getattr(args, 'diagnostics', []), problem('preflight_error', exc)])
    out = getattr(exc, 'output', None)
    try:
        if args is not None and getattr(args, 'created_output', False):
            out = args.output
        elif out is not None or args is not None and args.shot_mode:
            out = out or args.output
            out.mkdir(mode=0o700, parents=True, exist_ok=False)
        else:
            out = None
    except OSError:
        out = None
    if out is None:
        # Legacy early failures leave their requested destination untouched.
        # Never write diagnostics into an existing (possibly unrelated) run.
        try:
            out = Path(mkdtemp(prefix='episode-problems-', dir=Path(config).absolute().parent))
        except OSError:
            out = Path(mkdtemp(prefix='episode-problems-'))
    json_write(out/'problems.json', entries)
    print(f"{len(entries)} problem(s); see {out/'problems.json'}", file=sys.stderr)
    for row in entries[:8]:
        print(f"  {row['code']}: {row['message']}", file=sys.stderr)


def main(argv=None):
    arg = argparse.ArgumentParser(prog='podcast-video-kit', description=__doc__, allow_abbrev=False)
    arg.add_argument('--config', metavar='EPISODE.JSON', action='append', help='Local episode JSON (required)')
    options, extra = arg.parse_known_args(argv)
    if extra:
        arg.error('Move episode flags into episode.json and run podcast-video-kit --config episode.json; see README.md')
    if not options.config or len(options.config) != 1:
        arg.error('Provide exactly one --config EPISODE.JSON')
    args = None
    try:
        diagnostics = []
        args, cfg = load_config(options.config[0], diagnostics=diagnostics)
        args.diagnostics = diagnostics
        args.shot_mode = 'shots' in cfg
        build(args, cfg)
    except (OSError, ValueError, TypeError, KeyError, IndexError, StopIteration, BadZipFile,
            ParseError, wave.Error, subprocess.SubprocessError) as exc:
        try:
            write_problems(options.config[0], args, exc)
        except OSError as error:
            print(f'Cannot build episode: {exc} (cannot save problems.json: {error})', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
