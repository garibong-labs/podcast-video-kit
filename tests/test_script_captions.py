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

    def test_edge_estimates_and_true_adlibs_inside_and_outside_sentences(self):
        turns = [dict(speaker='B', text='XX begin end YY.')]
        words = [(0,.2,'oh'), (1,1.3,'hh'), (1.3,2,'begin'), (2,2.2,'uh'),
                 (2.2,2.6,' end'), (2.6,2.8,' hh'), (4,4.4,' um')]
        projection = sentence_plan(turns, words, _match_alignment(turns, words))
        self.assertEqual([(r['text'],r['start'],r['end']) for r in projection.interpolated],
                         [('XX',1,1.3), ('YY.',2.6,2.8)])
        self.assertEqual([(w.text,w.speaker) for w in projection.extras], [('oh',''),('uh',''),('um','')])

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
        turns = [dict(text='Start now.', speaker='A'), dict(text='ZZ!', speaker='B'),
                 dict(text='Last words.', speaker='A')]
        words = [(0,1,'Start now'), (2,3,' Last words')]
        match = _match_alignment(turns,words)
        aligned, _, _, _, cues = _caption_plan(turns,words,match,38,'script')
        self.assertIsNone(aligned[1]['start'])
        self.assertIsNone(aligned[1]['end'])
        self.assertEqual([c['text'] for c in cues], ['Start now.','Last words.'])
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
