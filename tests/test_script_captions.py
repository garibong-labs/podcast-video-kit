import unittest

from podcast_video_kit.episode import _match_alignment, _caption_plan, captions, character_start_times
from podcast_video_kit.script_captions import DisplayWord, group_captions, sentence_plan, sentence_ranges, turn_listing
from podcast_video_kit.shots import resolve_shots


class ScriptCaptions(unittest.TestCase):
    def test_sentence_boundaries_preserve_code_punctuation_and_repeated_offsets(self):
        text = 'Use tools.run and 2.5. Again?  Again! Done'
        spans = list(sentence_ranges(text))
        self.assertEqual([text[a:b] for a,b in spans], ['Use tools.run and 2.5.', 'Again?', 'Again!', 'Done'])
        self.assertEqual(list(sentence_ranges('One.')), [(0,4)])

    def test_sentence_coverage_and_distinct_anchor_errors(self):
        turns = [dict(speaker='A', text='Run foo_x now. Zzzzzzzq. Done!')]
        words = [(0,.4,'Run'), (.4,.8,' hmm'), (.8,1.2,' now'), (1.2,1.4,' q'), (1.4,2,' Done')]
        matches = _match_alignment(turns, words)
        projection = sentence_plan(turns, words, matches)
        code, missing, final = projection.sentences
        self.assertEqual((code['coverage'], code['spoken']), (.6, True))
        self.assertEqual((missing['coverage'], missing['spoken'], missing['start'], missing['end']),
                         (.125, False, None, None))
        self.assertEqual((final['turn'], final['index'], final['start'], final['end']), (1,3,1.4,2))
        aligned, _, _, _, cues = _caption_plan(turns, words, matches, 54, 'script')
        self.assertEqual([c['text'] for c in cues], ['Run foo_x now.', 'q', 'Done!'])
        self.assertEqual(cues[1]['speaker'], '')
        self.assertIn('[not in recording: Zzzzzzzq.]', turn_listing(aligned, projection.sentences))
        rows = [{'from': {'turn':1, 'phrase':p}, 'visual':{'type':'hosts'}} for p in ('foo_x','q.')]
        issues = []
        resolve_shots(rows, aligned, character_start_times(words,matches), issues, [missing])
        self.assertEqual([p['code'] for p in issues], ['anchor_unmatched_audio','anchor_in_unspoken_sentence'])
        self.assertIn('not in the recording', issues[1]['message'])
        rows = [{'from':{'turn':1,'phrase':'q. Done'}, 'visual':{'type':'hosts'}}]
        plan = resolve_shots(rows, aligned, character_start_times(words,matches), [], [missing])
        self.assertEqual(plan[0]['from']['time'], 1.4)

    def test_interpolated_words_and_partial_word_exact_endpoints(self):
        turns = [{'speaker':'B', 'text':'begin XX YY last?!'}]
        words = [(0,.5,'begin'), (.5,.9,' hmm'), (.9,1.5,' hmm'), (1.5,2,'last')]
        projection = sentence_plan(turns, words, _match_alignment(turns, words))
        self.assertEqual([(r['word'],r['text'],r['start'],r['end']) for r in projection.interpolated],
                         [(2,'XX',.5,1.),(3,'YY',1.,1.5)])
        self.assertEqual([(w.start,w.end) for w in projection.words], [(0,.5),(.5,1.),(1.,1.5),(1.5,2)])
        self.assertEqual(projection.extras, [])
        turns[0]['text'] = 'xABCy!'
        words = [(0,1,'zABCu')]
        projection = sentence_plan(turns, words, _match_alignment(turns, words))
        self.assertEqual((projection.words[0].start, projection.words[0].end), (.2,.8))
        self.assertEqual(projection.interpolated, [])

    def test_untimed_sentence_edges_share_the_adjacent_timed_word(self):
        # Nothing follows (or precedes) the timed words, so the open edge has no time of its own.
        for text, expected in [('begin end XX YY.', ['end', 'XX', 'YY.']), ('XX YY begin end.', ['XX', 'YY', 'begin'])]:
            turns = [dict(speaker='B', text=text)]
            words = [(0,.5,'begin'), (.5,1,' end')]
            projection = sentence_plan(turns, words, _match_alignment(turns, words))
            self.assertTrue(all(w.end > w.start for w in projection.words), text)
            self.assertEqual([r['text'] for r in projection.interpolated], expected)
            shared = [r['text'] for r in projection.interpolated if r.get('shared')]
            self.assertEqual(shared, [expected[0] if text.startswith('begin') else expected[-1]])
            self.assertEqual((projection.words[0].start, projection.words[-1].end), (0, 1))

    def test_a_word_shared_by_both_edges_is_reported_once_with_its_final_interval(self):
        turns = [dict(speaker='B', text='XX Begin YY.')]
        projection = sentence_plan(turns, [(0,1,'Begin')], _match_alignment(turns, [(0,1,'Begin')]))
        final = [(w.text, w.start, w.end) for w in projection.words]
        self.assertEqual(final, [('XX',0,.5), ('Begin',.5,.75), ('YY.',.75,1)])
        self.assertEqual([(r['text'], r['start'], r['end'], r.get('shared', False)) for r in projection.interpolated],
                         [('XX',0,.5,False), ('Begin',.5,.75,True), ('YY.',.75,1,False)])

    def test_zero_duration_cues_join_a_same_speaker_neighbour(self):
        def word(text, start, end, speaker='B', sep=' ', last=False):
            return DisplayWord(text, sep, speaker, start, end, last)
        full = [word(f'word{i:02}', i*.4, i*.4+.4, sep='' if i == 0 else ' ') for i in range(8)]
        for tail in (['short.'], ['tail', 'words', 'remain', 'here.']):
            cues = group_captions(full + [word(t, 3.2, 3.2, last=t.endswith('.')) for t in tail], 38)
            self.assertTrue(all(c['end'] > c['start'] for c in cues), tail)
            self.assertTrue(cues[-1]['text'].endswith(' '.join(tail)))
        lead = [word('lead', 0, 0, sep=''), word('next', 0, .5), word('words.', .5, 1, last=True)]
        self.assertEqual([(c['text'], c['start'], c['end']) for c in group_captions(lead, 4)],
                         [('lead next', 0, .5), ('words.', .5, 1)])
        alone = [word('A says.', 0, 1, 'A', sep='', last=True), word('zero', 1, 1, last=True), word('C', 2, 3, 'A')]
        self.assertEqual([c['end'] > c['start'] for c in group_captions(alone, 54)], [True, False, True])

    def test_edge_estimates_own_interior_asr_and_preserve_exterior_adlibs(self):
        turns = [dict(speaker='B', text='XX begin end YY.')]
        words = [(0,.2,'oh'), (1,1.3,'hh'), (1.3,2,'begin'), (2,2.2,'uh'),
                 (2.2,2.6,' end'), (2.6,2.8,' hh'), (4,4.4,' um')]
        projection = sentence_plan(turns, words, _match_alignment(turns, words))
        self.assertEqual([(r['text'],r['start'],r['end']) for r in projection.interpolated],
                         [('XX',1,1.3), ('YY.',2.6,2.8)])
        self.assertEqual([(w.text,w.speaker) for w in projection.extras], [('oh',''),('um','')])

    def test_spoken_code_owns_unmatched_asr_between_adjacent_script_tokens(self):
        turns = [dict(speaker='A', text='def tile_count(n): return n')]
        words = [(0, .1, 'def'), (.1, .4, ' tile_count(n)'), (.4, .7, ' zzz'),
                 (.7, .9, ' return'), (.9, 1, ' n')]
        cues = _caption_plan(turns, words, _match_alignment(turns, words), 38, 'script')[-1]
        self.assertEqual([(c['speaker'], c['text'], c['start'], c['end']) for c in cues],
                         [('A', 'def tile_count(n): return n', 0, 1)])

    def test_gap_between_sentences_of_one_speaker_keeps_adlib(self):
        turns = [dict(speaker='B', text='Pick tiles! Count rows!')]
        words = [(0, .4, 'Pick tiles'), (.4, .5, ' zzz'), (.5, .9, ' Count rows')]
        cues = _caption_plan(turns, words, _match_alignment(turns, words), 38, 'script')[-1]
        self.assertEqual([(c['speaker'], c['text']) for c in cues],
                         [('B', 'Pick tiles!'), ('', 'zzz'), ('B', 'Count rows!')])

    def test_asr_assigned_to_a_partly_matched_sentence_edge_stays_assigned(self):
        turns = [dict(speaker='A', text='hexbin now!')]
        words = [(0, .1, 'zzz'), (.1, .3, ' bin'), (.3, .5, ' now')]
        projection = sentence_plan(turns, words, _match_alignment(turns, words))
        self.assertEqual(projection.sentences[0]['start'], .1)
        self.assertEqual(projection.extras, [])

    def test_run_audit_counts_every_intervening_cue_and_allows_touching_adlib(self):
        from tools.check_caption_runs import split_runs

        turns = [dict(speaker='B', text='batch_id = tile')]
        words = [(0, .3, 'batch_id'), (.3, .4, ' ='), (.6, .8, ' tile'), (.8, 1, ' zzz')]
        projection = sentence_plan(turns, words, _match_alignment(turns, words))
        owner = dict(speaker='B', text=turns[0]['text'], start=0, end=.8)
        adlib = dict(speaker='', text='zzz', start=.8, end=1)
        self.assertEqual(split_runs(projection, [owner, adlib]), [])
        for speaker in ('', 'A', 'B'):
            with self.subTest(speaker=speaker):
                middle = dict(speaker=speaker, text='zzz', start=.4, end=.6)
                cues = [dict(owner, text='batch_id =', end=.4), middle,
                        dict(owner, text='tile', start=.6), adlib]
                self.assertEqual(split_runs(projection, cues), [dict(start=0, end=.8, cues=[1, 2, 3])])

    def test_threshold_is_inclusive_and_episode_alignment_guard_still_applies(self):
        turns = [dict(speaker='A', text='catxxxxyyyyy. ' + 'Q'*35 + '. Listen again.')]
        words = [(0,.3,'cat'), (.3,1,' Listen again')]
        match = _match_alignment(turns, words)
        projection = sentence_plan(turns, words, match)
        self.assertEqual(projection.sentences[0]['coverage'], .25)
        self.assertTrue(projection.sentences[0]['spoken'])
        self.assertFalse(projection.sentences[1]['spoken'])
        with self.assertRaisesRegex(ValueError, 'reliably aligned'):
            _caption_plan(turns,words,match,38,'script')

    def test_a_wholly_unspoken_turn_has_no_invented_speaker_timing(self):
        turns = [dict(text='Start now!', speaker='A'), dict(text='ZZ!', speaker='B'),
                 dict(text='Last words!', speaker='A')]
        words = [(0,1,'Start now'), (2,3,' Last words')]
        match = _match_alignment(turns,words)
        aligned, _, _, _, cues = _caption_plan(turns,words,match,38,'script')
        self.assertIsNone(aligned[1]['start'])
        self.assertIsNone(aligned[1]['end'])
        self.assertEqual([c['text'] for c in cues], ['Start now!','Last words!'])
        raw_turns, *_ = _caption_plan(turns, words, match)
        self.assertIsNone(raw_turns[1]['start'])

    def test_breaks_prefer_sentences_then_clauses_then_words(self):
        def group(text, limit):
            words = [DisplayWord(s, ' ', 'A', i/8, (i+1)/8, s.endswith(('.','!','?')))
                     for i,s in enumerate(text.split())]
            return [c['text'] for c in group_captions(words,limit)]
        self.assertEqual(group('Go. Start here, keep going.',15), ['Go.','Start here,','keep going.'])
        self.assertEqual(group('Go. Stay! Next long sentence.',11), ['Go. Stay!','Next long','sentence.'])
        self.assertEqual(group('a b; c d e f g.', 10), ['a b;', 'c d e f g.'])
        self.assertEqual(group('one two three four.', 9), ['one two','three','four.'])

    def test_asr_override_uses_recording_text_and_preserves_legacy_grouping(self):
        turns = [dict(text='Go. Stay awhile.', speaker='A')]
        words = [(0,1,'Go.'), (1,2,' Stay'), (2,3,' awile.')]
        matches = _match_alignment(turns, words)
        self.assertEqual([c['text'] for c in _caption_plan(turns,words,matches,9,'asr')[-1]],
                         ['Go.', 'Stay', 'awile.'])
        self.assertEqual([c['text'] for c in _caption_plan(turns,words,matches,9,'script')[-1]],
                         ['Go.', 'Stay', 'awhile.'])
        aligned, _, _, counts, cues = _caption_plan(turns,words,matches,9)
        self.assertEqual(cues, captions(aligned,words,counts,9))
        self.assertEqual(cues[0]['text'], 'Go. Stay')

    def test_nested_brackets_and_internal_commas_survive_timing_limits(self):
        parts = '이제 보면 fn({key: [tile, 블록]}, tray) 끝이 납니다.'.split()
        words = [DisplayWord(part, ' ', 'A', i*2, i*2+.2) for i, part in enumerate(parts)]
        cues = group_captions(words, 30)
        self.assertIn('fn({key: [tile, 블록]}, tray)', [c['text'] for c in cues])
        self.assertFalse(any('forced_break' in c for c in cues))
        # A comma inside a list must not win over a later outside word.
        parts = 'Put [tile, block] here before lunch'.split()
        words = [DisplayWord(part, ' ', 'A', i/8, (i+1)/8) for i, part in enumerate(parts)]
        self.assertEqual(group_captions(words, 22)[0]['text'], 'Put [tile, block] here')

    def test_only_actual_splits_inside_an_oversized_span_are_flagged(self):
        parts = '먼저 (large tokens [a b] then many more words) 읽어요.'.split()
        words = [DisplayWord(part, ' ', 'A', i/8, (i+1)/8) for i, part in enumerate(parts)]
        cues = group_captions(words, 13)
        depth = 0
        for cue in cues:
            depth += cue['text'].count('(') - cue['text'].count(')')
            self.assertEqual('forced_break' in cue, depth > 0)
            self.assertEqual(cue['text'].count('['), cue['text'].count(']'))
        self.assertTrue(any('forced_break' in cue for cue in cues))
        self.assertEqual(' '.join(c['text'] for c in cues), ' '.join(parts))

    def test_code_runs_fit_as_whole_cues(self):
        for run in ('lambda n: n * 2.5를', 'lambda a, b: a + b', 'math.floor를',
                    'scale_fn = scale_up', 'count = count + size', 'for tile in tiles:',
                    'Two-part label이', '12, 24, 36'):
            with self.subTest(run=run):
                parts = ['표현은', *run.split(), '라고']
                words = [DisplayWord(part, ' ', 'A', i*2, i*2+.2)
                         for i, part in enumerate(parts)]
                cues = group_captions(words, len(run))
                self.assertEqual([cue['text'] for cue in cues], ['표현은', run, '라고'])
                self.assertFalse(any('forced_break' in cue for cue in cues))

    def test_unmarked_english_and_a_final_comma_can_break(self):
        for parts in (['Tile', 'Count에서.'], ['Tile', 'Count,', '다음']):
            with self.subTest(parts=parts):
                words = [DisplayWord(part, ' ', 'A', i, i+.1) for i, part in enumerate(parts)]
                cues = group_captions(words, 30)
                self.assertEqual([cue['text'] for cue in cues], parts)
                self.assertFalse(any('forced_break' in cue for cue in cues))

    def test_code_runs_follow_printed_whitespace_across_asr_pieces(self):
        words = [DisplayWord('먼저 pack', '', 'A', 0, .2),
                 DisplayWord('_tiles', '', 'A', 1, 1.2),
                 DisplayWord('= rows', ' ', 'A', 2, 2.2),
                 DisplayWord('다음', ' ', 'A', 3, 3.2)]
        cues = group_captions(words, 30)
        self.assertEqual([cue['text'] for cue in cues], ['먼저 pack_tiles = rows', '다음'])
        cues = group_captions(words, 10)
        self.assertEqual([cue['text'] for cue in cues], ['먼저 pack_tiles', '= rows', '다음'])
        self.assertEqual(['forced_break' in cue for cue in cues], [True, False, False])

    def test_short_merge_order_normalization_actual_fit_and_exceptions(self):
        from podcast_video_kit.script_captions import merge_short_cues

        def cue(text, start, end, speaker='A', separator=' '):
            return dict(text=text, start=start, end=end, speaker=speaker, _separator=separator)
        left, small, right = cue('Before', 0, 1), cue('Oh,', 1.6, 2), cue('Afterwards', 2, 3)
        def merge(rows, fits=lambda *args: True):
            return merge_short_cues(rows, fits)

        self.assertEqual([c['text'] for c in merge([left, small, right])], ['Before Oh,', 'Afterwards'])
        self.assertEqual(merge([small, right])[0]['text'], 'Oh, Afterwards')
        # Count normalized characters, respect the input separator, and
        # retain a forced cut only if that boundary survives the merge.
        flagged = dict(left, forced_break='oversized span')
        joined, = merge([flagged, cue('e....!', 1, 2, separator='')])
        self.assertEqual(joined['text'], 'Beforee....!')
        self.assertNotIn('forced_break', joined)
        self.assertNotIn('_separator', joined)
        self.assertEqual(merge([left, dict(small, forced_break='size')])[0]['forced_break'], 'size')
        for neighbor, reason in [(dict(left, speaker='B'), 'different speaker'),
                                 (dict(left, end=.99), 'gap exceeds')]:
            result = merge([neighbor, small])
            self.assertEqual(len(result), 2)
            self.assertIn(reason, result[1]['short_cue_reason'])
        measured = merge([left, small], lambda *args: False)
        self.assertIn('two-line fit', measured[1]['short_cue_reason'])
        self.assertEqual(merge([small])[0]['short_cue_reason'], 'only cue')
        self.assertEqual(len(merge([left, dict(small, text='abcdef')])), 2)
