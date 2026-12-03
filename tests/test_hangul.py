"""Render synthetic Hangul captions with the platform's CJK font."""
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
import wave

from PIL import Image

from podcast_video_kit.render import _wrap, load_font
from test_episode import cli_fixture, run_episode


FONT_CANDIDATES = [
    Path('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc'),
    Path('/System/Library/Fonts/AppleSDGothicNeo.ttc'),
]
if override := os.environ.get('PVK_TEST_CJK_FONT'):
    FONT_CANDIDATES = [Path(override)]
FONT = next((path for path in FONT_CANDIDATES if path.is_file()), None)


@unittest.skipUnless(FONT, 'Needs a Hangul font (set PVK_TEST_CJK_FONT)')
class HangulCaptions(unittest.TestCase):
    def test_hangul_glyphs_have_distinct_ink(self):
        font = load_font(FONT, 36)
        missing = bytes(font.getmask('\U0010ffff'))
        masks = [bytes(font.getmask(syllable)) for syllable in '가한']
        for mask in masks:
            self.assertTrue(any(mask))
            self.assertNotEqual(mask, missing)
        self.assertNotEqual(*masks)

    def test_hangul_caption_wraps_within_width(self):
        font = load_font(FONT, 36)
        text = '가나다라마바사아자차'
        width = 120
        lines = _wrap(text, font, width, max_lines=10)
        self.assertIsNotNone(lines)
        self.assertGreater(len(lines), 1)
        self.assertEqual(''.join(lines), text)
        for line in lines:
            left, _, right, _ = font.getbbox(line, anchor='ls')
            self.assertLessEqual(right - left, width)

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'Needs FFmpeg and ffprobe')
    def test_hangul_captions_encode_and_decode(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            captions = ['구름', '하늘']
            settings = cli_fixture(root, ['Script', f'A: {captions[0]}', f'B: {captions[1]}'])
            for name in ('a.png', 'b.png'):
                Image.new('RGB', (64, 80), 'green').save(root / name)
            with wave.open(str(root / 'narration.wav'), 'wb') as wav:
                wav.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
                wav.writeframes(b'\x00\x00' * 12000)
            words = [dict(start=i / 4, end=(i + 1) / 4, word=text) for i, text in enumerate(captions)]
            (root / 'input.json').write_text(json.dumps({'segments': [{'words': words}]}))
            out = root / 'preview'
            self.assertEqual(run_episode(root, settings, font=str(FONT.resolve()), words_json='input.json',
                                         preview=.5, output=out.name), 0)
            self.assertTrue((out / 'preview.mp4').is_file())
            verification = json.loads((out / 'verification.json').read_text())
            self.assertEqual(verification['decode'], 'PASS')
            self.assertEqual(verification['frames'], 12)
            srt = (out / 'captions.srt').read_text(encoding='utf-8')
            for text in captions:
                self.assertIn(text, srt)
