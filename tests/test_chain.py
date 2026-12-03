"""Synthetic schema and spoken-script cases for chain shots."""
import unittest

from podcast_video_kit.shots import check_script_values, missing_script_values, validate_shots
from test_shots import HOSTS, anchor, shot, step


class ChainSchema(unittest.TestCase):
    def check(self, visual, actions=(), data=None):
        issues = []
        cfg = dict(data=data if data is not None else {'run': [0, 2], 'bins': ['tile']},
                   snippets={'fold': 'let size = 2;'}, hosts=HOSTS,
                   shots=[shot('chain', steps=[step('tile', **a) for a in actions], **visual)])
        validate_shots(cfg, issues)
        return [(p['code'], p['shot'], p.get('step', 0)) for p in issues]

    def test_visual_and_library_references(self):
        self.assertEqual(self.check(dict(data='run', input='bins', snippet='fold'),
                                    [dict(show=2, mark=[1]), dict(show=0, mark=[])]), [])
        self.assertEqual(self.check(dict(data='run', input='bins'), data={'run': [0], 'bins': []}), [])
        for visual, data in [
            ({}, {}),
            ({'data': 'run'}, {'run': 2}),
            ({'data': 'run'}, {'run': []}),
            ({'data': 'run'}, {'run': [[2]]}),
            ({'data': 'run'}, {'run': [' -- ']}),
            ({'data': 'run', 'input': 'bins'}, {'run': [0], 'bins': 3}),
            ({'data': 'run', 'input': 'bins'}, {'run': [0], 'bins': [[3]]}),
        ]:
            with self.subTest(visual=visual, data=data):
                self.assertEqual(self.check(visual, data=data), [('invalid_field', 1, 0)])
        for key in ('data', 'input', 'snippet'):
            with self.subTest(key=key):
                self.assertEqual(self.check({'data': 'run', key: 'absent'}), [('unknown_reference', 1, 0)])
        self.assertEqual(self.check(dict(data='run', extra=2)), [('unknown_key', 1, 0)])

    def test_invalid_actions(self):
        visual = dict(data='run', input='bins')
        for actions in [{}, *(dict(show=x) for x in (True, -1, 1.5, 3)),
                        *(dict(mark=x) for x in ([0], [True], [2], [1, 1], '1'))]:
            with self.subTest(actions=actions):
                self.assertEqual(self.check(visual, [actions]), [('invalid_field', 1, 1)])
        for marks in ([], [1]):
            self.assertEqual(self.check(dict(data='run'), [dict(mark=marks)]), [('invalid_field', 1, 1)])
        self.assertEqual(self.check(visual, [dict(mark=[], extra=2)]), [('unknown_key', 1, 1)])


class ScriptValues(unittest.TestCase):
    def test_complete_number_tokens_and_exact_display_spelling(self):
        cases = [
            (70, ['70', '７０', '70과'], ['170', '70.5', 'v70', 'x_70', 'v170.70', 'seventy']),
            (240, ['240이라는'], []),
            (2.5, ['2.5'], ['2']),
            (2, ['2'], ['2.0']),
            (-3, ['-3', '−3', '(-3)'], ['5-3', 'x-3', '5 - 3', '- 3', ')-3', ']-3', '_-3']),
            (3, ['5-3', 'x-3', '5 - 3', '- 3'], ['-3', '−3']),
            (1000, ['1000'], ['1,000']),
        ]
        for value, present, absent in cases:
            for text in present + absent:
                with self.subTest(value=value, text=text):
                    self.assertEqual(missing_script_values(text, [value]), [value] if text in absent else [])

    def test_single_turn_and_multiturn_spans_of_reused_chain(self):
        turns = [dict(text=text) for text in ('Zero: 0. Skip 17.', 'TILE, bin 2. Skip 5. Skip 11.', 'After 5.')]
        omitted = []
        for i, phrases in enumerate((['Skip 17.'], ['Skip 5.', 'Skip 11.']), 1):
            for phrase in phrases:
                start = turns[i-1]['text'].index(phrase)
                omitted.append(dict(turn=i, raw_start=start, raw_end=start+len(phrase)))
        cfg = dict(data={'run': [0, 0, 2, 'tile-bin', 5, 11, 17, 'After']}, shots=[
            shot('chain', data='run', steps=[dict(at=anchor(2, 'missing phrase'), show=1)]),
            shot('chain', anchor(3), data='run')])
        issues = []
        checks = check_script_values(cfg, turns, omitted, issues)
        self.assertEqual([c['turns'] for c in checks], [[1, 2], [3, 3]])
        self.assertEqual([c['values'] for c in checks], [cfg['data']['run']]*2)
        self.assertEqual([c['missing'] for c in checks], [[5, 11, 17, 'After'], [0, 2, 'tile-bin', 11, 17]])
        self.assertEqual(issues[0], dict(code='not_in_script', shot=1, step=0, value=5, turns=[1, 2],
            message="Value 5 of data 'run' is not in the spoken script of turns 1-2"))
        self.assertEqual(len(issues), 9)
