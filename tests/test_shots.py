"""Synthetic shot contracts, from phrase planning through encoded media."""
import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageFont

from podcast_video_kit import episode, shot_layout as layout
from podcast_video_kit.config import load_config
from podcast_video_kit.problems import Problems
from podcast_video_kit.shot_render import ShotRenderer, face_box
from podcast_video_kit.shots import evaluate_shots, resolve_shots, states, validate_shots
from podcast_video_kit.snippets import evaluate, filter_indices, format_values
from test_episode import cli_fixture, docx, run_episode


def anchor(turn=1, phrase=None):
    return {'turn': turn} if phrase is None else {'turn': turn, 'phrase': phrase}


def shot(kind, start=None, steps=(), **fields):
    return {'from': start or anchor(), 'visual': dict(type=kind, **fields), 'steps': list(steps)}


def step(phrase, **actions):
    return dict(at=anchor(1, phrase), **actions)


HOSTS = {'face': {'A': [.5, .5, .38], 'B': [.5, .5, .38]}, 'order': ['B', 'A']}


class Planning(unittest.TestCase):
    def test_raw_phrase_offsets_repeated_phrases_and_unmatched(self):
        turns = [dict(text='Ｒed.', speaker='A'), dict(text='echo gap echo xxx', speaker='B')]
        words = [(0, .3, 'red'), (1, 1.4, 'echo'), (2, 2.3, 'gap'), (3, 3.4, 'echo')]
        match = episode._match_alignment(turns, words)
        times = episode.character_start_times(words, match)
        self.assertEqual(times[-3:], [None]*3)
        aligned, *_ = episode._timed_alignment(turns, words, match)
        rows = [shot('hosts', anchor(2, x)) for x in ('echo', 'gap', 'echo', 'xxx', 'absent', 'gap')]
        issues = []
        plan = resolve_shots(rows, aligned, times, issues)
        self.assertEqual([x['from']['time'] for x in plan], [1, 2, 3])
        self.assertEqual(plan[-1]['end'], 3.4)
        self.assertEqual([(p['code'], p['shot'], p['step'], p['turn']) for p in issues], [
            ('anchor_unmatched_audio', 4, 0, 2), ('anchor_not_found', 5, 0, 2), ('anchor_order', 6, 0, 2)])
        issues.clear()
        rows = [shot('hosts', anchor(1, 'ed')), shot('hosts', anchor(2, 'o')),
                shot('hosts', anchor(1)), shot('hosts', anchor(3))]
        plan = resolve_shots(rows, aligned, times, issues)
        self.assertAlmostEqual(plan[0]['from']['time'], .1)
        self.assertAlmostEqual(plan[1]['from']['time'], 1.3)
        self.assertEqual([p['code'] for p in issues], ['anchor_order', 'anchor_not_found'])

    def test_partial_match_and_cumulative_equal_time_cuts(self):
        turns = [dict(text='xyz apples red pears', start=1, end=4)]
        times = [None]*3 + [1]*6 + [2]*3 + [3]*5
        snippets = [shot('code', anchor(1, 'xyz apples'), snippet='raw', steps=[
            step('xyz apples', highlight=[1]), step('red', token='x'), step('pears', highlight=[2])])]
        issues = []
        rows = states(resolve_shots(snippets, turns, times, issues), 6)
        self.assertEqual(issues, [])
        self.assertEqual([(r['start'], r['end']) for r in rows], [(0,1),(1,2),(2,3),(3,4),(4,6)])
        self.assertEqual(rows[3]['actions'], {'highlight':[2], 'token':'x'})

    def test_subprocess_supports_statements_final_expression_and_json_subset(self):
        src = 'def twice(x):\n    return x * 2\nout = []\nfor n in seed:\n    out.append(twice(n))\nout'
        self.assertEqual(evaluate(src, {'seed': [2, 6]}), [4, 12])
        self.assertEqual(evaluate('list(filter(lambda n: n > 1, seed))', {'seed':[1,3]}), [3])
        for invalid in ('1 / 0', 'out = 1', 'float("inf")',
                        '[float("inf")]', '{"no": "objects"}', '[[2]]'):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                evaluate(invalid, {'seed': []})
        with patch('podcast_video_kit.snippets.subprocess.run', side_effect=subprocess.TimeoutExpired('worker', 2)):
            with self.assertRaisesRegex(ValueError, 'time limit'):
                evaluate('1', {})

    def test_worker_accepts_ordinary_python_and_standard_library(self):
        cases = [
            ('from functools import reduce\nreduce(lambda a, b: a + b, seed, 0)', 5),
            ('from functools import reduce\nreduce(lambda a, b: a if a > b else b, seed)', 3),
            ('" small tile ".strip().upper()', 'SMALL TILE'),
            ('import math\nmath.prod(seed)', 6),
            ('import itertools\nlist(itertools.accumulate(seed))', [2, 5]),
            ('x = 0\nwhile x < 4:\n    x += 1\nx', 4),
            ('class Tile:\n    size = 3\nTile().size', 3),
            ('print(seed)\nseed.__class__.__name__', 'list'),
        ]
        for source, expected in cases:
            with self.subTest(source=source):
                self.assertEqual(evaluate(source, {'seed': [2, 3]}), expected)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'tile.txt'
            path.write_text('tile')
            self.assertEqual(evaluate('with open(path) as f:\n    tile = f.read()\ntile',
                                      {'path': str(path)}), 'tile')

    def test_worker_data_names_shadow_builtins(self):
        self.assertEqual(evaluate('sum', {'sum': 7}), 7)
        with self.assertRaisesRegex(ValueError, 'not callable'):
            evaluate('sum([2, 3])', {'sum': 7})

    def test_worker_limits_and_unavailable_package_report_snippet_errors(self):
        for source, message in [
            ('while True:\n    pass\n0', 'limit'),
            ('import socket\nsocket.create_connection(("127.0.0.1", 1))', 'network access is disabled'),
            ('import PIL\n1', 'No module named'),
            ('"x" * 1000001', 'exceeds 1 MB'),
        ]:
            with self.subTest(source=source):
                issues = []
                cfg = dict(snippets={'demo': source}, data={'seed': 1},
                           shots=[shot('trace', snippet='demo', input='seed')])
                self.assertEqual(evaluate_shots(cfg, issues), {})
                self.assertEqual([row['code'] for row in issues], ['snippet_error'])
                self.assertIn(message, issues[0]['message'])

    def test_worker_memory_limit(self):
        if sys.platform.startswith('linux'):
            with self.assertRaisesRegex(ValueError, 'MemoryError'):
                evaluate('bytearray(512 << 20)\n1', {})
        else:
            import resource
            inherited = list(resource.getrlimit(resource.RLIMIT_AS))
            self.assertEqual(evaluate('import resource\nlist(resource.getrlimit(resource.RLIMIT_AS))', {}),
                             inherited)

    def test_unreadable_worker_result_reports_snippet_error(self):
        for source in [
            'import sys\nsys.exit(0)',
            'import os\nos.write(1, b"tile")\n2',
            'import os\nos.write(1, bytes([255]))\n2',
            'import os\nos.write(1, b"1")\n2',
        ]:
            with self.subTest(source=source):
                cfg = dict(snippets={'demo': source}, data={'seed': 1},
                           shots=[shot('trace', snippet='demo', input='seed')])
                issues = []
                self.assertEqual(evaluate_shots(cfg, issues), {})
                self.assertEqual([(p['code'], p['message']) for p in issues],
                                 [('snippet_error', 'demo: snippet produced no readable result')])

    def test_evaluation_cache_foreign_code_and_display(self):
        cfg = dict(snippets={'raw':'let x: i32 = 4;', 'calc':'sum(seed)', 'bad':'absent'},
                   data={'seed':[1,2]}, shots=[shot('code', snippet='raw'), shot('trace', snippet='calc',
                       input='seed', steps=[step('swap', swap_snippet='bad')]), shot('trace', snippet='calc', input='seed')])
        issues = []
        with patch('podcast_video_kit.shots.evaluate', wraps=evaluate) as worker:
            self.assertEqual(evaluate_shots(cfg, issues), {'calc':3})
        self.assertEqual(worker.call_count, 2)
        self.assertEqual((issues[0]['code'], issues[0]['shot'], issues[0]['step']), ('snippet_error', 2, 1))
        self.assertEqual(format_values([3.125], '{:.1f}'), (['3.1'], True))
        self.assertEqual(format_values([3.1], '.1f'), (['3.1'], False))
        for value, spec in [(['a'], '.0f'), ([1], '1000000000d'), ([], '?')]:
            with self.assertRaises(ValueError):
                format_values(value, spec)

    def test_filter_detection_preserves_order_and_duplicate_indices(self):
        self.assertEqual(filter_indices([1,2,2,3], [2,2]), [1,2])
        self.assertEqual(filter_indices([1,2], []), [])
        self.assertEqual(filter_indices([1,2], [1,2]), [0,1])
        self.assertIsNone(filter_indices([1,2,3], [3,1]))
        self.assertIsNone(filter_indices([1,2], [2,3]))

    def test_schema_accepts_each_text_family_and_rejects_unknowns_and_typed_outputs(self):
        text = [shot('chapter', label='A', title='T', subtitle='S'),
                shot('question', number=2, text='Why?', steps=[step('two', related=[1])]),
                shot('definition', term='tree', text='a plant', steps=[step('tree', examples=['oak'], note='example')]),
                shot('bullets', title='Trees', items=['oak'], steps=[step('oak', show=1)]),
                shot('table', columns=['tree'], rows=[['oak']])]
        issues = []
        validate_shots(dict(hosts=HOSTS, shots=text), issues)
        self.assertEqual(issues, [])
        bad = [shot('trace', snippet='missing', input='seed', output=[999],
                    steps=[step('bad', display='.1f'), step('worse', reveal_output='true')])]
        validate_shots(dict(hosts=HOSTS, shots=bad), issues)
        self.assertEqual({p['code'] for p in issues}, {'unknown_reference','unknown_key','invalid_field'})
        self.assertTrue(all(p['shot'] == 1 for p in issues))

    def test_layout_specific_caption_grouping_and_skeletons(self):
        turns = [dict(start=0, end=2, speaker='A')]
        words = [(0,1,'가'*22),(1,2,'나'*21)]
        self.assertEqual(len(episode.captions(turns, words)), 1)
        self.assertEqual(len(episode.captions(turns, words, cue_limit=layout.CUE_LIMIT)), 2)
        left = layout.skeleton(['foo = []', 'foo.append(2)', 'foo_bar = 3'])
        right = layout.skeleton(['bar = []', 'bar.append(5)', 'foo_bar = 3'])
        self.assertEqual([a == b for a,b in zip(left,right)], [True,False,True])


class EpisodeFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        self.config = root/'episode.json'
        params = cli_fixture(root, ['Script', 'A: Add one now', 'B: Again'])
        for speaker, color in [('a', '#ac5555'), ('b', '#547ca3')]:
            Image.new('RGB', (160, 130), color).save(root/f'{speaker}.png')
        with wave.open(str(root/'narration.wav'), 'wb') as wav:
            wav.setparams((1, 2, 24_000, 0, 'NONE', 'not compressed'))
            wav.writeframes(b'\x00\x10'*24_000)
        (root/'font.ttf').write_bytes(ImageFont.load_default(size=20).font_bytes)
        words = [(0.13,.25,'Add'), (.25,.50,' one'), (.50,.65,' now'), (.75,.95,' Again')]
        (root/'cache.json').write_text(json.dumps({'segments':[{'words':[
            dict(word=w, start=a, end=b) for a,b,w in words]}]}))
        self.cfg = dict(params, words_json='cache.json', font='font.ttf', code_font='font.ttf',
                        hosts=HOSTS, output='out', snippets={'c':'[n + 1 for n in seed]'}, data={'seed':[2,5]},
                        shots=[shot('trace', snippet='c', input='seed', steps=[step('one', reveal_output=True)])])

    def run_cli(self, expected=0, **updates):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(run_episode(self.root, self.cfg, **updates), expected, err.getvalue())
        return self.root/updates.get('output', 'out')

    def test_show_relative_paths_collision_aggregate_and_mode_conflicts(self):
        shared = self.root/'shared'
        shared.mkdir()
        show = {'portrait_a':'a.png','code_font':'code.ttf','hosts':HOSTS}
        (shared/'show.json').write_text(json.dumps(show))
        self.config.write_text(json.dumps(self.cfg | {'show':'shared/show.json','preview':10,
            'preview_turns':[1,2], 'scenes':[], 'storyboard':True, 'rogue':5}))
        with self.assertRaises(Problems) as info:
            load_config(self.config)
        self.assertGreaterEqual(len(info.exception.entries), 7)
        cfg = {k:v for k,v in self.cfg.items() if k not in show}
        self.config.write_text(json.dumps(cfg | {'show':'shared/show.json','preview':900}))
        args, presentation = load_config(self.config)
        self.assertEqual((args.portrait_a, args.code_font), (shared/'a.png',shared/'code.ttf'))
        self.assertEqual(args.portrait_b, self.root/'b.png')
        self.assertEqual(presentation['hosts'], HOSTS)

    def test_schema_and_independent_planning_problems_in_one_run(self):
        cfg = [shot('hosts', typo=True), shot('hosts', anchor(1, 'missing')),
               shot('trace', snippet='bad', input='seed')]
        folder = self.run_cli(1, plan_only=True, shots=cfg, snippets={'bad':'1 / 0'})
        rows = json.loads((folder/'problems.json').read_text())
        self.assertEqual({p['code'] for p in rows}, {'unknown_key','anchor_not_found','snippet_error'})
        self.assertTrue((folder/'turns.txt').is_file())

    def test_remaining_zero_duration_caption_is_a_problem_not_an_srt_failure(self):
        def zero(cues, font, regions):
            return [*cues, dict(start=.95, end=.95, speaker='', text='zero')]
        with patch('podcast_video_kit.shot_render.finalize_captions', zero):
            folder = self.run_cli(1, plan_only=True)
        rows = json.loads((folder/'problems.json').read_text())
        self.assertEqual([(p['code'], p['time']) for p in rows], [('caption_zero_duration', .95)])
        self.assertFalse((folder/'captions.srt').exists())

    def test_plan_only_outputs_absolute_seconds_and_no_images(self):
        folder = self.run_cli(plan_only=True)
        plan = json.loads((folder/'plan.json').read_text())
        self.assertEqual(plan['shots'][0]['steps'][0]['at']['time'], .25)
        self.assertEqual(plan['shots'][0]['end'], .65)
        self.assertEqual(plan['snippet_outputs'], {'c':[3,6]})
        self.assertNotIn('script_values', plan)
        self.assertEqual((folder/'turns.txt').read_text().splitlines()[1], '2\tB\t0.750000\t0.950000\tAgain')
        self.assertEqual(list(folder.glob('*.png')), [])

    def test_chain_plan_checks_hidden_values_and_display_only_header(self):
        self.cfg.update(data={'run': ['one', 'Again']}, snippets={'header': 'let size = 2;'},
                        shots=[shot('chain', data='run', snippet='header',
                                    steps=[dict(at=anchor(2), show=1)])])
        folder = self.run_cli(plan_only=True)
        plan = json.loads((folder/'plan.json').read_text())
        check = dict(shot=1, data='run', turns=[1, 2], values=['one', 'Again'], missing=[])
        self.assertEqual(plan['script_values'], [check])
        self.assertEqual(plan['snippet_outputs'], {})
        self.cfg['data']['run'].append(5)
        for name, options in [('plan', {'plan_only': True}), ('board', {'storyboard': True}), ('full', {})]:
            with self.subTest(mode=name):
                folder = self.run_cli(1, output=name, **options)
                error, = json.loads((folder/'problems.json').read_text())
                self.assertEqual((error['code'], error['shot'], error['step'], error['value'], error['turns']),
                                 ('not_in_script', 1, 0, 5, [1, 2]))
                self.assertEqual(json.loads((folder/'plan.json').read_text())['script_values'][0]['missing'], [5])
                self.assertFalse((folder/'storyboard.png').exists())
                self.assertFalse((folder/'episode.mp4').exists())

    def test_chain_start_outside_script_only_reports_anchor_problem(self):
        folder = self.run_cli(1, plan_only=True, shots=[shot('chain', anchor(9), data='seed')])
        self.assertEqual([p['code'] for p in json.loads((folder/'problems.json').read_text())], ['anchor_not_found'])
        self.assertEqual(json.loads((folder/'plan.json').read_text())['script_values'], [])

    def test_chain_report_survives_independent_schema_errors(self):
        shots = [shot('chain', anchor(0), data='seed'), shot('chain', data='seed', snippet='absent')]
        folder = self.run_cli(1, plan_only=True, shots=shots)
        check, = json.loads((folder/'plan.json').read_text())['script_values']
        self.assertEqual(check, dict(shot=2, data='seed', values=[2, 5], missing=[2, 5], turns=[1, 1]))
        errors = json.loads((folder/'problems.json').read_text())
        self.assertEqual([e['shot'] for e in errors if e['code'] == 'not_in_script'], [2, 2])

    def test_chain_omits_sentences_absent_from_the_recording(self):
        docx(self.root/'script.docx', ['Script', 'A: Add one now. 77.', 'B: Again'])
        folder = self.run_cli(1, plan_only=True, shots=[shot('chain', data='run')], data={'run': ['one', 77]})
        plan = json.loads((folder/'plan.json').read_text())
        self.assertEqual([s['text'] for s in plan['unspoken_sentences']], ['77.'])
        self.assertEqual(plan['script_values'][0]['missing'], [77])
        error, = json.loads((folder/'problems.json').read_text())
        self.assertEqual((error['code'], error['turns']), ('not_in_script', [1, 1]))

    def test_chain_row_limits_apply_before_reveals(self):
        for field in ('data', 'input'):
            with self.subTest(field=field):
                visual = {'data': 'seed', field: 'wide'}
                folder = self.run_cli(1, output=field, storyboard=True, shots=[shot('chain', **visual)],
                                      data={'seed': ['one'], 'wide': ['one']*7})
                error, = json.loads((folder/'problems.json').read_text())
                self.assertEqual((error['code'], error['message'], error['step']),
                                 ('card_overflow', 'Value row is wider than the card', 0))

    def test_chain_stable_positions_fills_and_arrows(self):
        cfg = dict(data={'run': [0, 'tile', 123456789], 'sizes': [2, 3]}, snippets={'header': 'sizes'})
        material = layout.Material(self.root/'font.ttf', self.root/'font.ttf', cfg, {})
        plain = Image.new('RGB', layout.SIZE, layout.PAPER)
        for header in ({}, {'snippet': 'header'}):
            for inputs in ({}, {'input': 'sizes'}):
                with self.subTest(header=header, inputs=inputs):
                    visual = dict(type='chain', data='run', **header, **inputs)
                    marks = ([], [], [1], [1, 2]) if inputs else ([],)*4
                    layers = [material.layer(dict(visual=visual, actions=dict(show=n, mark=m)))
                              for n, m in enumerate(marks)]
                    self.assertEqual(len({im.tobytes() for im in layers}), 4)
                    _, top, _, bottom = ImageChops.difference(layers[-1], plain).getbbox()
                    self.assertLessEqual(abs((top-layout.CARD[1])-(layout.CARD[3]-bottom)), 1)
                    out_y = bottom - layout.BOX_H
                    in_y = out_y - (layout.OUTPUT_Y-layout.INPUT_Y)
                    xs = [layout.SIZE[0]//2 + i*(layout.BOX_W+layout.GAP) for i in (-1, 0, 1)]
                    ins = [layout.SIZE[0]//2 + i*(layout.BOX_W+layout.GAP)//2 for i in (-1, 1)]
                    for n, im in enumerate(layers):
                        self.assertIsNone(layout.occlusion(im))
                        for i, x in enumerate(xs):
                            color = layout.PAPER if i >= n else layout.HIGHLIGHT if i+1 == n else layout.BOX_FILL
                            self.assertEqual(im.getpixel((x, out_y+8)), ImageColor.getrgb(color))
                        if inputs:
                            for i, x in enumerate(ins, 1):
                                color = layout.HIGHLIGHT if i in marks[n] else layout.BOX_FILL
                                self.assertEqual(im.getpixel((x, in_y+8)), ImageColor.getrgb(color))
                                color = layout.MUTED if i in marks[n] else layout.PAPER
                                self.assertEqual(im.getpixel((x, in_y+layout.BOX_H+layout.ARROW_HALF)),
                                                 ImageColor.getrgb(color))
                            if marks[n]:
                                self.assertEqual(im.getpixel((xs[n-1], out_y-layout.ARROW_HEAD)),
                                                 ImageColor.getrgb(layout.MUTED))
                        # Midpoints in the gaps remain empty until both boxes are visible.
                        for i, (x, y) in enumerate(zip(xs, xs[1:]), 2):
                            color = layout.MUTED if n >= i else layout.PAPER
                            self.assertEqual(im.getpixel(((x+y)//2, out_y+layout.BOX_H//2)), ImageColor.getrgb(color))
                    edge = (xs[0]-15, out_y, xs[0]+15, out_y+layout.BOX_BORDER)
                    self.assertEqual(layers[1].crop(edge).tobytes(), layers[-1].crop(edge).tobytes())
                    if inputs:
                        edge = (ins[0]-15, in_y, ins[0]+15, in_y+layout.BOX_BORDER)
                        self.assertEqual(layers[0].crop(edge).tobytes(), layers[-1].crop(edge).tobytes())

    def test_chain_can_hide_values_and_clear_marks_independently(self):
        row = shot('chain', {'turn': 1, 'time': 0}, data='seed', input='seed',
                   steps=[dict(at={'time': 1}, mark=[2]), dict(at={'time': 2}, show=2),
                          dict(at={'time': 3}, show=0), dict(at={'time': 4}, mark=[])])
        material = layout.Material(self.root/'font.ttf', self.root/'font.ttf', self.cfg, {})
        layers = [material.layer(s).tobytes() for s in states([dict(row, end=5)], 5)]
        self.assertEqual(len(set(layers)), 3)
        self.assertEqual(layers[1], layers[3])
        self.assertEqual(layers[0], layers[4])

    def test_card_caption_occlusion_and_overflow_preflight(self):
        src = 'W'*250
        self.cfg['snippets'] = {'big':src}
        self.cfg['shots'] = [shot('code', snippet='big'), shot('values', anchor(1,'now'), name='v', data='seed'),
                             shot('chapter', anchor(2), label='X', title='Y', subtitle='Z')]
        original = layout.Material.layer
        def with_corner(material, state):
            layer = original(material, state)
            ImageDraw.Draw(layer).text((135, 507), 'corner', fill='black')
            return layer
        with patch.object(layout.Material, 'layer', with_corner):
            folder = self.run_cli(1, storyboard=True)
        rows = json.loads((folder/'problems.json').read_text())
        self.assertEqual({p['code'] for p in rows}, {'occlusion','card_overflow'})
        self.assertEqual([p['shot'] for p in rows if p['code']=='occlusion'], [2, 3])
        overlap = next(p for p in rows if p['code']=='occlusion')
        self.assertEqual((overlap['shot'],overlap['step'],overlap['turn'],overlap['time']), (2,0,1,.5))
        self.assertLess(overlap['bbox'][0], overlap['bbox'][2])
        self.assertFalse((folder/'audio.m4a').exists())
        # Only cues in the window are fitted. A single long ASR token cannot be regrouped.
        cache = json.loads((self.root/'cache.json').read_text())
        cache['segments'][0]['words'][-1]['word'] += 'q'*250
        (self.root/'cache.json').write_text(json.dumps(cache))
        cfg = [shot('values', name='seed', data='seed')]
        self.run_cli(storyboard=True, preview_turns=[1,1], output='first', shots=cfg, caption_text='asr')
        folder = self.run_cli(1, storyboard=True, output='second', shots=cfg, caption_text='asr')
        self.assertIn('caption_overflow', {p['code'] for p in json.loads((folder/'problems.json').read_text())})

    def test_window_includes_only_visible_storyboard_states(self):
        rows = self.cfg['shots']+[shot('chapter', anchor(2), label='L',title='T',subtitle='S')]
        folder = self.run_cli(storyboard=True, preview_turns=[1,1], shots=rows)
        frames = sorted(folder.glob('state-*.png'))
        self.assertEqual(len(frames), 2)
        with Image.open(frames[0]) as initial, Image.open(frames[1]) as revealed:
            self.assertEqual(initial.size, layout.SIZE)
            self.assertIsNotNone(ImageChops.difference(initial,revealed).crop((300,330,980,450)).getbbox())
            self.assertEqual(initial.getpixel((150,630)), (58,86,114))  # logical B, dimmed
            self.assertEqual(initial.getpixel((1130,500)), (255,203,129))  # A's ring
        self.assertTrue((folder/'hosts-check.png').is_file())
        self.assertTrue((folder/'storyboard.png').is_file())
        self.assertFalse(any(folder.glob('*.wav')))
        self.assertFalse(any(folder.glob('*.m4a')))
        self.assertFalse(any(folder.glob('*.mp4')))

    def test_material_marks_token_skeleton_filter_and_conditional_format_note(self):
        snippets = {'first':'tot = []\ntot.append(2)', 'second':'res = []\nres.append(3)',
                    'filtered':'seed[1:]', 'rounded':'[2.125, 3.5]'}
        material = layout.Material(self.root/'font.ttf', self.root/'font.ttf',
                                   {'snippets':snippets, 'data':{'seed':[2,5]}},
                                   {'filtered':[5], 'rounded':[2.125,3.5]})
        def draw(visual, **actions):
            return material.layer(dict(visual=visual, actions=actions))
        code = dict(type='code', snippet='first', caption='a new list')
        highlighted = draw(code, highlight=[2])
        underlined = draw(code, highlight=[2], token='append')
        self.assertIsNotNone(ImageChops.difference(highlighted,underlined).getbbox())
        caption = draw(code, highlight=[2], reveal_caption=True)
        self.assertIsNotNone(ImageChops.difference(highlighted,caption).getbbox())
        compared = draw(dict(type='code_compare', left='first', right='second', titles=['a','b']),
                        mark_same=True, mark_diff=True)
        colors = {rgb for _,rgb in compared.getcolors(compared.width*compared.height)}
        from PIL import ImageColor
        self.assertTrue({ImageColor.getrgb(layout.SAME),ImageColor.getrgb(layout.DIFF)} <= colors)
        trace = dict(type='trace', snippet='filtered', input='seed')
        filtered = draw(trace, reveal_output=True)
        colors = {rgb for _,rgb in filtered.getcolors(filtered.width*filtered.height)}
        self.assertIn(ImageColor.getrgb(layout.DROP_INK), colors)
        swap = dict(reveal_output=True, swap_snippet='rounded', display='.1f')
        note = draw(trace, **swap, display_note='rounded')
        other = draw(trace, **swap, display_note='another note')
        self.assertIsNotNone(ImageChops.difference(note, other).getbbox())
        material.outputs['rounded'] = [2.1,3.5]
        self.assertIsNone(ImageChops.difference(draw(trace, **swap, display_note='A'),
                                                draw(trace, **swap, display_note='B')).getbbox())

    def test_plan_and_srt_keep_forced_cuts_and_explain_short_cues(self):
        from test_episode import docx
        from podcast_video_kit.script_captions import MIN_CUE_CHARS
        tokens = 'List (longword anotherword thirdword fourthword lastword) now.'.split()
        run = 'tile_count = previous_count + incoming_count'
        docx(self.root/'script.docx', ['Script', 'A: '+' '.join(tokens), 'B: '+run, 'A: Yes.'])
        timeline = [dict(word=' '+w, start=i/16, end=(i+1)/16)
                    for i, w in enumerate([*tokens, *run.split(), 'Yes.'])]
        (self.root/'cache.json').write_text(json.dumps({'segments': [{'words': timeline}]}))
        out = self.run_cli(plan_only=True, shots=[])
        cues = json.loads((out/'plan.json').read_text())['captions']
        self.assertTrue(any(c.get('forced_break') and '(' in c['text'] for c in cues))
        code_cues = [c for c in cues if c['speaker'] == 'B']
        self.assertGreater(len(code_cues), 1)
        self.assertEqual(' '.join(c['text'] for c in code_cues), run)
        for cue in code_cues[:-1]:
            self.assertEqual(cue['forced_break'], 'code run exceeds cue length limit')
        self.assertNotIn('forced_break', code_cues[-1])
        self.assertEqual(cues[-1]['short_cue_reason'], 'previous: different speaker')
        self.assertTrue(all(c.get('short_cue_reason') for c in cues
                            if len(episode.normalized(c['text'])) < MIN_CUE_CHARS))
        self.assertEqual((out/'captions.srt').read_text(), episode.srt(cues))

    def test_short_merge_measures_both_caption_boxes_across_a_cut(self):
        from podcast_video_kit.shot_render import caption_regions, finalize_captions
        regions = caption_regions([dict(start=0, end=2, visual={'type': 'hosts'}),
                                   dict(start=2, end=3, visual={'type': 'chapter'})], None)
        # Find the longest W string the narrower box can actually fit at
        # minimum size in this fixture font. The next word fits only wide.
        fitter = layout.CaptionFitter(self.root/'font.ttf')
        word = 'W'
        while True:
            try:
                fitter.fit_caption(word+'W', layout.CAPTION)
            except ValueError:
                break
            word += 'W'
        def join(end):
            return finalize_captions([dict(start=0, end=1, text=word, speaker='A', _separator=''),
                                      dict(start=1, end=end, text='W', speaker='A', _separator='')],
                                     self.root/'font.ttf', regions)
        self.assertEqual(len(join(1.5)), 1)
        result = join(2.2)
        self.assertEqual(len(result), 2)
        self.assertIn('two-line fit', result[1]['short_cue_reason'])

    def test_question_overflow_reports_its_anchor_without_clipping(self):
        prompt = ' '.join(['Oversized question']*100)
        folder = self.run_cli(1, storyboard=True, shots=[shot('question', number=1, text=prompt)])
        rows = json.loads((folder/'problems.json').read_text())
        self.assertEqual([(p['code'], p['shot'], p['step']) for p in rows], [('card_overflow', 1, 0)])
        self.assertFalse(list(folder.glob('state-*.png')))

    def test_text_card_reveals_and_bullet_positions(self):
        from PIL import ImageColor
        from podcast_video_kit import text_cards as card
        material = layout.Material(self.root/'font.ttf', None, {}, {})
        paper = Image.new('RGB', layout.SIZE, layout.PAPER)

        def render(visual, **actions):
            layer = material.layer(dict(visual=visual, actions=actions))
            bbox = ImageChops.difference(layer, paper).getbbox()
            self.assertIsNotNone(bbox)
            self.assertLessEqual(abs((bbox[1]-layout.CARD[1])-(layout.CARD[3]-bbox[3])), 1)
            self.assertIsNone(layout.occlusion(layer))
            return layer

        def has_color(layer, color):
            return ImageColor.getrgb(color) in {rgb for _, rgb in layer.getcolors(layer.width*layer.height)}

        chapter = render(dict(type='chapter', label='Unit', title='Tiles', subtitle='A workshop'))
        self.assertTrue(has_color(chapter, card.ACCENT))
        self.assertTrue(has_color(chapter, card.MUTED))
        question = dict(type='question', number=3, text='How many tiles fit on a tray?')
        self.assertFalse(has_color(render(question), card.SAND))
        self.assertTrue(has_color(render(question, related=[4, 5]), card.SAND))
        definition = dict(type='definition', term='Tray', text='A flat container')
        self.assertFalse(has_color(render(definition), card.GREEN))
        note = render(definition, note='Keep it level')
        self.assertTrue(has_color(note, card.GREEN))
        examples = render(definition, note='Keep it level', examples=['Wood', 'Steel'])
        self.assertTrue(has_color(examples, card.SAND))
        self.assertTrue(has_color(examples, card.GREEN))
        table = render(dict(type='table', columns=['Use', 'Description'],
                            rows=[['Stack', 'Arrange trays in a vertical pile']]))
        self.assertTrue(has_color(table, card.SAND))

        bullets = dict(type='bullets', title='Review', items=['Count the tiles', 'Stack the trays'])
        hidden, first, both = (render(bullets, show=n) for n in range(3))
        self.assertTrue(has_color(hidden, card.PALE_INK))
        self.assertTrue(has_color(first, card.PALE_CIRCLE))
        self.assertFalse(has_color(both, card.PALE_CIRCLE))
        # Each transition repaints exactly one row. Its 48px circle fixes
        # the top and bottom ink bounds even when the glyphs change colour.
        a = ImageChops.difference(hidden, first).getbbox()
        b = ImageChops.difference(first, both).getbbox()
        self.assertEqual((a[0], a[3]-a[1]), (b[0], card.CIRCLE))
        self.assertEqual(b[3]-b[1], card.CIRCLE)
        self.assertLess(a[3], b[1])
        self.assertEqual(ImageChops.difference(hidden, paper).getbbox(),
                         ImageChops.difference(both, paper).getbbox())

        # A wrapped last row can extend below the circle. The reveal must
        # still leave the title and the complete first row pixel-identical.
        bullets['items'][-1] = 'Move every tray to its labeled shelf. '*7
        first, both = (render(bullets, show=n) for n in (1, 2))
        top = ImageChops.difference(first, paper).getbbox()[1]
        self.assertGreater(ImageChops.difference(first, both).getbbox()[1], top+card.CIRCLE)

    def test_table_allocates_space_to_the_wider_column_and_wraps_its_cells(self):
        from podcast_video_kit.text_cards import CELL_X, MEASURE, TextCard
        material = layout.Material(self.root/'font.ttf', None, {}, {})
        card = TextCard(material, layout.CARD[3]-layout.CARD[1])
        description = 'ample space for each group '*15
        for row in (['I', description], [description, 'I']):
            with self.subTest(row=row), patch.object(card, 'text', wraps=card.text) as fit:
                table = card.table(dict(columns=['X', 'Y'], rows=[row]), {})
                widths = {c.args[0]: c.kwargs['width'] for c in fit.call_args_list}
                self.assertGreater(widths[description], widths['I'])
                self.assertEqual(widths[description]+widths['I']+4*CELL_X, table.width)
                self.assertEqual(table.width, MEASURE)
                self.assertLessEqual(table.height, card.height)

    def test_code_caption_uses_same_mono_size_arrow_accent_and_clearance(self):
        material = layout.Material(self.root/'font.ttf', self.root/'font.ttf',
                                   {'snippets': {'sample': 'x = []'}}, {})
        # Capture the actual drawing calls to verify the selected face and
        # point size, as well as the final pixel clearance after centering.
        code, caption = [], []
        orig_text = ImageDraw.ImageDraw.text
        orig_multi = ImageDraw.ImageDraw.multiline_text
        def record_code(draw, xy, text, *args, **kwargs):
            if text == 'x = []':
                code.append(kwargs['font'])
            return orig_text(draw, xy, text, *args, **kwargs)
        def record_caption(draw, xy, text, *args, **kwargs):
            if text == '→ collect(x)':
                caption.append(kwargs['font'])
            return orig_multi(draw, xy, text, *args, **kwargs)
        with patch.object(ImageDraw.ImageDraw, 'text', record_code), \
                patch.object(ImageDraw.ImageDraw, 'multiline_text', record_caption):
            image = material.layer(dict(visual=dict(type='code', snippet='sample', caption='collect(x)'),
                                        actions=dict(highlight=[1], reveal_caption=True)))
        self.assertEqual(code, caption)
        self.assertEqual(code, [material.mono(layout.CODE_SIZE)])
        from PIL import ImageColor
        colors = {k: ImageColor.getrgb(k) for k in (layout.HIGHLIGHT, layout.ACCENT)}
        rows = {k: [] for k in colors}
        for y in range(layout.CARD[1], layout.CARD[3]):
            scan = {rgb for _, rgb in image.crop((0, y, image.width, y+1)).getcolors(image.width)}
            for k, rgb in colors.items():
                if rgb in scan:
                    rows[k].append(y)
        self.assertGreaterEqual(min(rows[layout.ACCENT])-max(rows[layout.HIGHLIGHT])-1, 40)

    def test_optional_studio_and_full_frame_fallback(self):
        from podcast_video_kit.shot_render import Hosts
        self.config.write_text(json.dumps(self.cfg))
        args, cfg = load_config(self.config)
        args.output.mkdir()
        issues = []
        hosts = Hosts(args,cfg,issues)
        left, right = hosts.draw(None,'A',0), hosts.draw(None,'B',0)
        self.assertEqual(left.getpixel((320,200)), (172,85,85))
        self.assertEqual(right.getpixel((960,200)), (84,124,163))
        self.assertEqual(left.getpixel((0,0)), (172,85,85))
        self.assertEqual(hosts.background.getpixel((640,360)), (37,55,73))
        studio = Image.new('RGB', (128,72), (200,100,80))
        args.studio_wide = self.root/'studio.png'
        studio.save(args.studio_wide)
        hosts = Hosts(args,cfg,issues)
        self.assertEqual(issues, [])
        self.assertEqual(hosts.draw(None,'B',0).getpixel((10,10)), (200,100,80))
        self.assertEqual(hosts.background.getpixel((10,10)), (90,45,36))

    def test_material_content_is_centered_for_each_visual_and_step(self):
        cfg = dict(self.cfg, snippets={'one':'x = 1','two':'y = 2','expr':'sum(seed)'})
        material = layout.Material(self.root/'font.ttf', self.root/'font.ttf', cfg, {'expr':7})
        for visual, actions in [
            (dict(type='code', snippet='one'), {}),
            (dict(type='code', snippet='one', caption='result'), {'reveal_caption':True,'highlight':[1]}),
            (dict(type='code_compare', left='one', right='two', titles=['L','R']), {'mark_diff':True}),
            (dict(type='values', name='Seeds', data='seed'), {}),
            (dict(type='trace', snippet='expr', input='seed'), {}),
            (dict(type='trace', snippet='expr', input='seed'), {'reveal_output':True}),
        ]:
            with self.subTest(visual=visual, actions=actions):
                layer = material.layer(dict(visual=visual, actions=actions))
                _, top, _, bottom = ImageChops.difference(layer,Image.new('RGB',layout.SIZE,layout.PAPER)).getbbox()
                self.assertLessEqual(abs((top-layout.CARD[1])-(layout.CARD[3]-bottom)),1)
                self.assertIsNone(layout.occlusion(layer))

    def test_speaker_cut_holds_last_heard_voice_in_gaps_and_uses_wide_caption(self):
        self.cfg['mouth_motion'] = {'A':[.5,.53,.25]}
        self.config.write_text(json.dumps(self.cfg))
        args, cfg = load_config(self.config)
        args.output.mkdir()
        turns = [dict(start=.2,end=.45,speaker='A'),dict(start=.6,end=.9,speaker='B')]
        gaps = [dict(start=.6,end=.65)]
        cues = [dict(start=0,end=1,speaker='A',text='A short caption.')]
        issues = []
        r = ShotRenderer(args, cfg, args.font, turns, cues, gaps, states([],1), {}, (0,1), issues)
        self.assertEqual(issues, [])
        for t, color in [(0,(84,124,163)),(.2,(172,85,85)),(.5,(172,85,85)),
                         (.62,(172,85,85)),(.65,(84,124,163)),(.95,(84,124,163))]:
            frame = r.at(t,.3)
            self.assertEqual(frame.getpixel((0,0)),color)
            self.assertEqual(frame.getpixel((150,550)),color)
            self.assertNotEqual(frame.getpixel((180,620)),color)
        self.assertIsNotNone(ImageChops.difference(r.at(.3,.3),r.at(.3,0)).getbbox())
        self.assertIsNone(ImageChops.difference(r.at(.5,.3),r.at(.5,0)).getbbox())
        # Nonsequential frame requests must select the same camera.
        self.assertEqual(r.at(.62).getpixel((1279,719)), (172,85,85))
        self.assertEqual(set(r.caption_text), {(0,layout.HOST_CAPTION)})

    def test_cli_caption_mode_defaults_override_and_informational_summary(self):
        self.cfg['shots'] = [shot('hosts')]
        self.config.write_text(json.dumps(self.cfg | {'caption_text':'typo'}))
        with self.assertRaisesRegex(ValueError,'caption_text'):
            load_config(self.config)
        cache = json.loads((self.root/'cache.json').read_text())
        cache['segments'][0]['words'][1]['word'] = ' 1'
        (self.root/'cache.json').write_text(json.dumps(cache))
        folder = self.run_cli(plan_only=True)
        plan = json.loads((folder/'plan.json').read_text())
        self.assertEqual(plan['caption_text'], 'script')
        self.assertEqual(plan['interpolated_words'][0]['text'], 'one')
        self.assertIn('Add one now', (folder/'captions.srt').read_text())
        for name in ('legacy','explicit'):
            cfg = self.cfg.copy()
            if name == 'legacy':
                del cfg['shots']
            else:
                cfg['caption_text'] = 'asr'
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(run_episode(self.root,cfg,plan_only=True,output=name),0)
            self.assertIn('Unspoken sentences: 0 of 2',err.getvalue())
            self.assertIn('\n1\n', (self.root/name/'captions.srt').read_text())
            raw_plan = json.loads((self.root/name/'plan.json').read_text())
            self.assertEqual(raw_plan['captions'][1]['speaker'], '')

    def test_invalid_inputs_keep_independent_agent_feedback(self):
        self.cfg.update(snippets=4, hosts={'order':['A','A']}, shots=[
            shot('trace', anchor(1,'missing'), snippet='unknown', input='seed'),
            shot('values', name='too wide', data='many')], data={'seed':[2,3],'many':list(range(9))})
        folder = self.run_cli(1, storyboard=True)
        rows = json.loads((folder/'problems.json').read_text())
        self.assertTrue({'unknown_reference','invalid_field','anchor_not_found','card_overflow'}
                        <= {p['code'] for p in rows})
        self.assertFalse((folder/'storyboard.png').exists())

    def test_face_bounds_exif_mouth_poses_live_ring_and_transition_pixels(self):
        source = Image.new('RGBA', (160,130), '#aa6040')
        draw = ImageDraw.Draw(source)
        draw.rectangle((67,66,93,71), fill='black')
        tagged = Image.Exif()
        tagged[274] = 6
        source.transpose(Image.Transpose.ROTATE_90).save(self.root/'a.png', exif=tagged)
        self.assertEqual(face_box(source, [.5,.5,.4]), (16,1,144,129))
        with self.assertRaises(ValueError):
            face_box(source, [.5,.1,.4])
        self.cfg['mouth_motion'] = {'A':[.5,.53,.2]}
        self.cfg['shots'] = [shot('values', anchor(1,'one'), name='N', data='seed')]
        self.config.write_text(json.dumps(self.cfg))
        args, cfg = load_config(self.config)
        args.output.mkdir()
        turns = [{'start':0,'end':1,'speaker':'A'}]
        cues = [dict(start=.4,end=.6,speaker='A',text='active')]
        row = dict(visual=cfg['shots'][0]['visual'], steps=[], end=.75)
        rows = states([dict(row, **{'from':{'time':.25,'turn':1}})], 1)
        issues = []
        r = ShotRenderer(args, cfg, args.font, turns, cues, [], rows, {}, (0,1), issues)
        self.assertEqual(issues, [])
        for time in (0,.125,.25,.65,.75):
            self.assertEqual(r.at(time).mode,'RGB')
        self.assertEqual(r.at(.125).getpixel((640,40)), Image.blend(r.at(0), r.at(.25), .5).getpixel((640,40)))
        self.assertIsNotNone(ImageChops.difference(r.at(.3,0),r.at(.3,.5)).crop((1005,505,1255,720)).getbbox())
        self.assertIsNotNone(ImageChops.difference(r.at(.4),r.at(.3)).crop(layout.CAPTION).getbbox())
        r.storyboard(args.output)
        with Image.open(args.output/'state-0002.png') as rendered:
            self.assertIsNone(ImageChops.difference(rendered, r.at(.25)).getbbox())

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'needs FFmpeg')
    def test_preview_and_full_encode_verify_aac_and_exact_turn_window(self):
        folder = self.run_cli(preview_turns=[1,1])
        report = json.loads((folder/'verification.json').read_text())
        self.assertEqual((report['mode'],report['preview_offset'],report['frames'],report['decode']),
                         ('preview', .13, 13, 'PASS'))
        self.assertAlmostEqual(report['audio_seconds'], .52, delta=.05)
        folder = self.run_cli(output='full')
        report = json.loads((folder/'verification.json').read_text())
        self.assertEqual((report['frames'],report['mode'],report['decode']), (24,'full','PASS'))
        self.assertEqual(len(report['aac_sha256']),64)
        self.assertTrue((folder/'hosts-check.png').is_file())

    def test_preview_turn_number_checked_after_alignment(self):
        folder = self.run_cli(1, preview_turns=[1,3])
        self.assertTrue((folder/'turns.txt').is_file())
        self.assertEqual(json.loads((folder/'problems.json').read_text())[0]['code'], 'invalid_window')
