"""Synthetic worker, validation and material contracts for fold traces."""
from itertools import combinations
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageChops, ImageColor, ImageFont

from podcast_video_kit import shot_layout as layout
from podcast_video_kit.shots import evaluate_shots, validate_shots
from podcast_video_kit.snippets import _evaluate, evaluate, evaluate_with_folds
from test_shots import HOSTS, shot, step


TOTAL = 'from functools import reduce\nreduce(lambda acc, x: acc + x, seed, 0)'
UNSEEDED = 'reduce(lambda acc, x: acc + x, seed)'


def config(source, inputs, *actions):
    steps = [step(f'item {i}', **action) for i, action in enumerate(actions, 1)]
    return dict(hosts=HOSTS, snippets={'total': source}, data={'seed': inputs},
                shots=[shot('trace', snippet='total', input='seed', steps=steps)])


class Worker(unittest.TestCase):
    def test_seeded_and_unseeded_accumulators(self):
        data = {'seed': [3, 4, 5]}
        for source, chain, initial in [(TOTAL, [0, 3, 7, 12], True), (UNSEEDED, [3, 7, 12], False)]:
            with self.subTest(source=source):
                self.assertEqual(evaluate_with_folds(source, data),
                                 (12, [dict(items=data['seed'], accumulators=chain, initial=initial)]))
                self.assertEqual(evaluate(source, data), 12)

    def test_failed_calls(self):
        for source, message in [
            (UNSEEDED, 'empty iterable'),
            ('reduce(sum, seed, 0, 1)', 'at most 3 arguments'),
            ('reduce(lambda a, x: x / a, [1], 0)', 'division by zero'),
        ]:
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, message):
                evaluate(source, {'seed': []})

    def test_worker_reduce_type_errors_and_per_evaluation_log(self):
        for source in [UNSEEDED, 'reduce(max, seed, 0, 1)']:
            with self.assertRaises(TypeError):
                _evaluate(source, {'seed': []})
        source = 'reduce(lambda a, x: a + reduce(max, [x]), seed, 0)'
        records = _evaluate(source, {'seed': [3, 4]})['folds']
        self.assertEqual([r['items'] for r in records], [[3, 4], [3], [4]])
        self.assertEqual(_evaluate('1', {})['folds'], [])

    def test_import_whitelist(self):
        for statement in ['import functools', 'from functools import partial', 'from functools import *',
                          'from functools import reduce as r', 'from functools import reduce, partial',
                          'from .functools import reduce', 'def helper():\n    from functools import reduce',
                          'if 1:\n    from functools import reduce']:
            with self.subTest(statement=statement), self.assertRaisesRegex(ValueError, 'unsupported Python syntax: Import'):
                evaluate(statement + '\n1', {})

    def test_calls_inside_functions_and_lambdas_record_individually(self):
        source = ('def total(xs):\n    return reduce(lambda a, x: a + x, xs, 0)\n'
                  'again = lambda xs: reduce(max, xs)\n[total(seed), again(seed)]')
        value, records = evaluate_with_folds(source, {'seed': [3, 4, 5]})
        self.assertEqual(value, [12, 5])
        self.assertEqual([r['accumulators'] for r in records], [[0, 3, 7, 12], [3, 4, 5]])

    def test_nondisplayable_records_keep_only_marker(self):
        for source, data, expected in [
            ('reduce(lambda a, x: a + [x], seed, [])', [2, 3], [2, 3]),
            ('reduce(lambda a, x: a + len(x), seed, 0)', [[2], [3]], 2),
            ('reduce(lambda a, x: a if x else 1, seed, max)', [0], 1),
        ]:
            with self.subTest(source=source):
                self.assertEqual(evaluate_with_folds(source, {'seed': data}), (expected, [{'displayable': False}]))

    def test_output_limit_includes_records(self):
        with self.assertRaisesRegex(ValueError, 'exceeds 1 MB'):
            evaluate('reduce(lambda a, x: a, seed, 0)', {'seed': ['a'*1000]*1000})


class Validation(unittest.TestCase):
    def test_schema_requires_nonnegative_integer(self):
        for index in (True, -1, 1.5):
            issues = []
            validate_shots(config(TOTAL, [3], dict(fold_step=index)), issues)
            self.assertEqual([(p['code'], p['step']) for p in issues], [('invalid_field', 1)])

    def test_conflicting_action_reported_at_introduction_in_either_order(self):
        for actions in [
            [dict(fold_step=0, reveal_output=True)],
            [dict(reveal_output=False), dict(fold_step=0)],
            [dict(fold_step=0), dict(reveal_output=False)],
        ]:
            issues = []
            validate_shots(config(TOTAL, [3], *actions), issues)
            self.assertEqual([(p['code'], p['shot'], p['step']) for p in issues],
                             [('invalid_field', 1, len(actions))])

    def test_fold_checks_identify_the_step_and_anchor(self):
        for source, inputs, message in [
            ('sum(seed)', [3], 'exactly one reduce call'),
            (UNSEEDED + '\n' + UNSEEDED, [3], 'exactly one reduce call'),
            ('reduce(max, reversed(seed))', [3, 4], 'reduce over the trace input'),
            ('reduce(max, [seed])', 3, 'reduce over the trace input'),
            ('reduce(lambda a, x: a + [x], seed, [])', [3], 'not displayable'),
        ]:
            cfg = config(source, inputs, dict(fold_step=0))
            issues = []
            evaluate_shots(cfg, issues)
            self.assertEqual([(p['code'], p['shot'], p['step'], p['turn'], p['phrase']) for p in issues],
                             [('snippet_error', 1, 1, 1, 'item 1')])
            self.assertIn(message, issues[0]['message'])
            cfg['shots'][0]['steps'] = []
            self.assertIn('total', evaluate_shots(cfg, issues := []))
            self.assertEqual(issues, [])

    def test_format_checks_entire_chain_even_before_changed_label_is_drawn(self):
        cfg = config('reduce(lambda a, x: str(x), seed, 0)', [3], dict(fold_step=0, display='.1f', display_note='Round'))
        issues = []
        evaluate_shots(cfg, issues)
        self.assertEqual([(p['code'], p['step']) for p in issues], [('snippet_error', 1)])
        self.assertIn('numeric', issues[0]['message'])

    def test_empty_and_singleton_bounds_with_and_without_initial(self):
        for source, inputs, chain in [(TOTAL, [], [0]), (TOTAL, [3], [0, 3]), (UNSEEDED, [3], [3])]:
            with self.subTest(source=source, inputs=inputs):
                cfg = config(source, inputs, *(dict(fold_step=i) for i in range(len(chain)+1)))
                issues, folds = [], {}
                self.assertEqual(evaluate_shots(cfg, issues, folds), {'total': chain[-1]})
                self.assertEqual(folds['total']['accumulators'], chain)
                self.assertEqual([(p['code'], p['step']) for p in issues], [('invalid_field', len(chain)+1)])

    def test_rewind_and_swap_validate_each_effective_snippet_once(self):
        cfg = config(TOTAL, [3, 4, 5], dict(fold_step=3), dict(fold_step=1, swap_snippet='plain'),
                     dict(swap_snippet='bad'), dict(swap_snippet='total'))
        cfg['snippets'].update(plain=UNSEEDED, bad='sum(seed)')
        issues, folds = [], {}
        with patch('podcast_video_kit.snippets.evaluate_with_folds', wraps=evaluate_with_folds) as worker:
            self.assertEqual(evaluate_shots(cfg, issues, folds), {'total': 12, 'plain': 12, 'bad': 12})
        self.assertEqual(worker.call_count, 3)
        self.assertEqual(set(folds), {'total', 'plain'})
        self.assertEqual([(p['code'], p['step']) for p in issues], [('snippet_error', 3)])


class FoldLayout(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.font = Path(tmp.name)/'font.ttf'
        self.font.write_bytes(ImageFont.load_default(size=20).font_bytes)

    def material(self, source, inputs):
        cfg = config(source, inputs, dict(fold_step=0))
        issues, folds = [], {}
        outputs = evaluate_shots(cfg, issues, folds)
        self.assertEqual(issues, [])
        return layout.Material(self.font, self.font, cfg, outputs, folds), cfg['shots'][0]['visual']

    def test_fixed_chain_positions_highlights_and_centering(self):
        material, visual = self.material(TOTAL, [3, 4, 5])
        layers, positions = [], []
        for index in range(4):
            with patch.object(material, 'label', wraps=material.label) as labels:
                layer = material.layer(dict(visual=visual, actions=dict(fold_step=index)))
            calls = [call.args for call in labels.call_args_list]
            self.assertEqual(calls[0][1], TOTAL)
            positions.append([args[2] for args in calls if args[3] == layout.OUTPUT_Y + layout.BOX_H//2])
            self.assertEqual([args[1] for args in calls[4:]], ['0', '3', '7', '12'][:index+1])
            paper = Image.new('RGB', layer.size, layout.PAPER)
            _, top, _, bottom = ImageChops.difference(layer, paper).getbbox()
            self.assertLessEqual(abs(top + bottom - sum(layout.CARD[1::2])), 1)
            self.assertIsNone(layout.occlusion(layer))
            # Both rows are translated together when the material is centered.
            output_y = bottom - layout.BOX_H + layout.BOX_PAD_Y
            input_y = output_y - (layout.OUTPUT_Y - layout.INPUT_Y)
            for i, args in enumerate(calls[1:4]):
                color = (layout.SAME if i < index-1 else layout.HIGHLIGHT if i == index-1 else layout.BOX_FILL)
                self.assertEqual(layer.getpixel((args[2], input_y)), ImageColor.getrgb(color))
            for i, x in enumerate(positions[-1]):
                color = layout.HIGHLIGHT if i == index else layout.BOX_FILL
                self.assertEqual(layer.getpixel((x, output_y)), ImageColor.getrgb(color))
            for left, right in zip(positions[-1], positions[-1][1:]):
                self.assertEqual(layer.getpixel(((left + right)//2, bottom-layout.BOX_H//2)),
                                 ImageColor.getrgb(layout.MUTED))
            arrow_y = bottom - layout.BOX_H - layout.ARROW_HEAD
            arrow_color = layout.MUTED if index else layout.PAPER
            self.assertEqual(layer.getpixel((positions[-1][-1], arrow_y)), ImageColor.getrgb(arrow_color))
            layers.append(layer)
        for a, b in combinations(layers, 2):
            self.assertIsNotNone(ImageChops.difference(a, b).getbbox())
        for xs in positions:
            self.assertEqual(xs, positions[-1][:len(xs)])

    def test_empty_singleton_strings_and_long_labels(self):
        for source, inputs, index, expected in [
            (TOTAL, [], 0, ['[]', '0']),
            (TOTAL, [123456789], 1, ['123456789', '0', '123456789']),
            (UNSEEDED, ['a'], 0, ["'a'", "'a'"]),
            (UNSEEDED, ['a', 'b'], 1, ["'a'", "'b'", "'a'", "'ab'"]),
        ]:
            with self.subTest(inputs=inputs):
                material, visual = self.material(source, inputs)
                with patch.object(material, 'label', wraps=material.label) as labels:
                    layer = material.layer(dict(visual=visual, actions={'fold_step': index}))
                self.assertEqual([call.args[1] for call in labels.call_args_list[1:]], expected)
                if source == UNSEEDED and len(inputs) == 1:
                    colors = {rgb for _, rgb in layer.getcolors(layer.width * layer.height)}
                    self.assertNotIn(ImageColor.getrgb(layout.BOX_FILL), colors)

    def test_note_depends_on_visible_labels(self):
        material, visual = self.material('reduce(lambda a, x: a + x, seed, 0.0)', [0.125])
        for index, shown in [(0, False), (1, True)]:
            with patch.object(material, 'label', wraps=material.label) as labels:
                material.layer(dict(visual=visual, actions=dict(fold_step=index, display='.1f', display_note='Rounded')))
            text = [call.args[1] for call in labels.call_args_list]
            self.assertEqual('Rounded' in text, shown)
            if shown:
                self.assertIn('0.1', text)
