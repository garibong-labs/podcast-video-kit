"""Synthetic show, portrait and frame fixtures for both rendering paths."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image, ImageChops, ImageDraw, ImageFont

from podcast_video_kit import shot_layout as layout
from podcast_video_kit.config import load_config
from podcast_video_kit.mouth import MAX_RING_MAE, read_portrait
from podcast_video_kit.problems import Problems
from podcast_video_kit.render import Renderer
from podcast_video_kit.shot_render import ShotRenderer
from podcast_video_kit.shots import states


class MouthFrameTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.config = self.root/'episode.json'
        self.shared = self.root/'show'
        self.shared.mkdir()
        self.point = [.5, .5, .10]
        self.poses = {}
        for speaker in 'AB':
            original = Image.new('RGB', (240, 160), '#d0a080')
            draw = ImageDraw.Draw(original)
            for x in range(0, 240, 8):
                draw.rectangle((x, 0, x+2, 159), fill='#384c53')
            original.save(self.shared/f'{speaker}.png')
            self.poses[speaker] = []
            for i in range(4):
                frame = original.copy()
                # A conspicuous re-render far from the landmark must never reach the output.
                frame.paste('white', (0, 0, 12, 12))
                frame.paste(self.color(speaker, i), (110, 75, 131, 86))
                name = f'{speaker}_{i}.png'
                frame.save(self.shared/name)
                self.poses[speaker].append(name)
        self.show = dict(portrait_a='A.png', portrait_b='B.png', mouth_frames=self.poses,
                         mouth_motion={s: self.point for s in 'AB'},
                         hosts={'face': {s: [.5, .5, .25] for s in 'AB'}})
        self.episode = dict(show='show/config.json', script='script.docx', narration='voice.wav',
                            output='out', words_json='words.json', shots=[])
        self.font = self.root/'font.ttf'
        self.font.write_bytes(ImageFont.load_default(size=16).font_bytes)

    @staticmethod
    def color(speaker, index):
        return (40+50*index, 170 if speaker == 'A' else 70, 220)

    def load(self):
        (self.shared/'config.json').write_text(json.dumps(self.show))
        self.config.write_text(json.dumps(self.episode))
        return load_config(self.config)

    def test_declaring_file_and_schema(self):
        _, cfg = self.load()
        self.assertEqual(cfg['mouth_frames']['B'][2], self.shared/'B_2.png')
        self.episode['mouth_frames'] = self.show.pop('mouth_frames')
        self.assertEqual(self.load()[1]['mouth_frames']['B'][2], self.root/'B_2.png')
        for frames in ({'A': ['a']*3}, {'B': ['b']*5}, {'C': ['c']*4}, {'B': [None]*4}):
            self.episode['mouth_frames'] = frames
            with self.subTest(frames=frames), self.assertRaisesRegex(Problems, 'mouth_frames'):
                self.load()
        self.episode['mouth_frames'] = self.poses
        del self.show['mouth_motion']['B']
        with self.assertRaisesRegex(Problems, r'requires mouth_motion.B'):
            self.load()

    def test_feather_and_pixel_identity_outside_region(self):
        args, cfg = self.load()
        # A small uniform exposure difference makes the feather measurable.
        path = cfg['mouth_frames']['A'][1]
        with Image.open(path) as source:
            ImageChops.add(source, Image.new('RGB', source.size, (6, 6, 6))).save(path)
        original, _, frames = read_portrait(args.portrait_a, self.point, 'A', cfg['mouth_frames']['A'])
        posed = frames.pose(original, 1)
        expected = original.copy()
        expected.paste(posed.crop(frames.box), frames.box[:2])
        self.assertEqual(posed.tobytes(), expected.tobytes())
        self.assertEqual(posed.getpixel(frames.box[:2]), original.getpixel(frames.box[:2]))
        self.assertEqual(posed.getpixel((120, 80))[:3], tuple(v+6 for v in self.color('A', 1)))
        self.assertTrue(any(0 < posed.getpixel((x,80))[0]-original.getpixel((x,80))[0] < 6
                            for x in range(144, 159)))
        self.assertAlmostEqual(frames.scores[1], 6)

    def test_exif_oriented_frames_follow_landmarks_inside_transparent_margins(self):
        portrait = Image.new('RGBA', (200, 140))
        portrait.paste((130, 160, 190, 180), (20, 15, 170, 130))
        tag = Image.Exif()
        tag[274] = 6

        def save_rotated(image, name):
            path = self.shared/name
            image.transpose(Image.Transpose.ROTATE_90).save(path, exif=tag)
            return path

        base = save_rotated(portrait, 'rotated.png')
        # The mouth is deliberately off center. Its alpha must remain the portrait's.
        edited = portrait.copy()
        edited.paste((55, 22, 99, 255), (102, 77, 119, 84))
        path = save_rotated(edited, 'edit.png')
        _, bounds, frames = read_portrait(base, (.55, 80/140, .1), 'B', [path]*4)
        trimmed = portrait.crop(bounds)
        posed = frames.pose(trimmed, 0)
        self.assertEqual(posed.getpixel((110-bounds[0], 80-bounds[1])), (55, 22, 99, 180))
        self.assertEqual(posed.getchannel('A').tobytes(), trimmed.getchannel('A').tobytes())
        self.assertEqual(frames.scores, [0]*4)

    def test_metadata_and_shift_fail_shot_preflight_with_voice_index_and_value(self):
        args, cfg = self.load()
        args.output.mkdir()
        with Image.open(args.portrait_a) as original:
            original.resize((160, 240)).save(cfg['mouth_frames']['A'][0])
            original.convert('RGBA').save(cfg['mouth_frames']['A'][1])
            tag = Image.Exif()
            tag[274] = 3
            original.save(cfg['mouth_frames']['A'][2], exif=tag)
            ImageChops.offset(original, 3, 0).save(cfg['mouth_frames']['A'][3])
        issues = []
        ShotRenderer(args, cfg, self.font, [], [], [], states([], 1), {}, (0, 1), issues)
        self.assertEqual([(p['code'], p['voice'], p['index']) for p in issues],
                         [('mouth_frame_size', 'A', i) for i in range(3)]
                         + [('mouth_frame_misaligned', 'A', 3)])
        self.assertGreater(issues[-1]['value'], MAX_RING_MAE)
        self.assertFalse((args.output/'hosts-check.png').exists())

    def test_shot_selection_in_both_views(self):
        args, cfg = self.load()
        args.output.mkdir()
        turns = [dict(speaker='A', start=0, end=1), dict(speaker='B', start=1, end=2)]
        gaps = [dict(start=.5, end=.6)]
        shots = [dict(visual=dict(type='chapter', label='X', title='Y', subtitle='Z'),
                      steps=[], end=2, **{'from': {'turn': 1, 'time': 0}})]
        issues = []
        hosts = ShotRenderer(args, cfg, self.font, turns, [], gaps, states([], 2), {}, (0, 2), issues)
        cards = ShotRenderer(args, cfg, self.font, turns, [], gaps, states(shots, 2), {}, (0, 2), issues)
        self.assertEqual(issues, [])
        for t, rms, speaker, level in [(0, 0, 'A', 0), (.15, .009, 'A', 1), (.25, .03, 'A', 2),
                                        (.4, .2, 'A', 3), (.52, .2, 'A', 0), (1.4, .2, 'B', 3)]:
            with self.subTest(time=t):
                self.assertEqual(hosts.at(t, rms).getpixel((640, 360)), self.color(speaker, level))
                card = cards.at(t, rms)
                for voice, center in zip('AB', layout.CENTRES):
                    expected = self.color(voice, level if voice == speaker else 0)
                    if voice != speaker or .5 <= t < .6:
                        expected = tuple(round(v*layout.DIM) for v in expected)
                    self.assertEqual(card.getpixel(center), expected)
        with Image.open(args.output/'hosts-check.png') as sheet:
            self.assertGreater(sheet.height, 2*(layout.DIAMETER+50))

    def test_single_file_legacy_room_uses_authored_rest_and_speaking_frames(self):
        self.episode = {**self.episode, **self.show}
        del self.episode['show'], self.episode['shots']
        self.config = self.shared/'episode.json'
        args, cfg = self.load()
        turns = [dict(start=0, end=7, speaker='A')]
        renderer = Renderer(args.portrait_a, args.portrait_b, self.font, 'Show', turns, [], [],
                            mouth_motion=cfg['mouth_motion'], mouth_frames=cfg['mouth_frames'],
                            unmatched_words=[dict(start=4, end=5)])
        for i, rms, level in ((0, 0, 0), (12, .03, 2), (80, .2, 3), (100, .2, 0)):
            with self.subTest(frame=i):
                frame = renderer.frame(i, rms)
                point = (343, 304) if i < 72 else (822, 297)
                self.assertEqual(frame.getpixel(point), self.color('A', level))
                if i < 72:
                    self.assertEqual(frame.getpixel((937, 304)), self.color('B', 0))
