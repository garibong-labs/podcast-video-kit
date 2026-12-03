"""Synthetic show, portrait and frame fixtures for both rendering paths."""
import json
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFont

from podcast_video_kit import shot_layout as layout
from podcast_video_kit.config import load_config
from podcast_video_kit.mouth import (MAX_RING_RESIDUAL, MAX_RING_TONE, FrameFit, RingScores,
                                     _frame_regions, _tone_match, read_portrait)
from podcast_video_kit.problems import Problems
from podcast_video_kit.render import Renderer
from podcast_video_kit.shot_render import ShotRenderer, _cover_mouth_box, _source_sample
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
        path = cfg['mouth_frames']['A'][1]
        with Image.open(path) as source:
            frame = source.copy()
        # Cross the feather, the surrounding ring and the corners of the bounding box.
        frame.paste('white', (138, 82, 148, 83))
        frame.putpixel((142, 69), (255, 255, 255))
        frame.save(path)
        original, _, frames = read_portrait(args.portrait_a, self.point, 'A', cfg['mouth_frames']['A'])
        posed = frames.pose(original, 1)
        y, x = np.ogrid[:160, :240]
        outside = ((x+.5-120)/22.8)**2 + ((y+.5-82.4)/14.4)**2 >= 1
        np.testing.assert_array_equal(np.asarray(posed)[outside], np.asarray(original)[outside])
        self.assertLess(original.getpixel((141, 82))[0], posed.getpixel((141, 82))[0])
        self.assertLess(posed.getpixel((141, 82))[0], 255)

    def test_tone_matching_constant_and_gradient(self):
        args, cfg = self.load()
        with Image.open(args.portrait_a) as source:
            base = np.array(source, dtype=int)
        x = np.arange(base.shape[1])
        slope = np.clip(np.rint((x-120)/4), -9, 9).astype(int)
        gradient = np.stack((7+slope, 4-slope, slope-2), axis=-1)
        for name, tint in [('constant', [9, 6, -3]), ('gradient', gradient)]:
            with self.subTest(tint=name):
                frame = base.copy()
                frame[77:84, 112:129] = [30, 32, 36]
                Image.fromarray((frame+tint).astype('uint8')).save(cfg['mouth_frames']['A'][0])
                original, _, frames = read_portrait(args.portrait_a, self.point, 'A', cfg['mouth_frames']['A'])
                posed = np.array(frames.pose(original, 0), dtype=int)[:, :, :3]
                _, _, _, box, mask = _frame_regions(original, self.point)
                skin = np.zeros(base.shape[:2], dtype=bool)
                l, t, r, b = box
                skin[t:b, l:r] = np.asarray(mask) == 255
                skin[77:84, 112:129] = False
                np.testing.assert_allclose(posed[skin], base[skin], atol=1)
                np.testing.assert_allclose(posed[80, 120], [30, 32, 36], atol=1)

    def test_identical_frame_and_unchanged_skin_are_exact(self):
        args, cfg = self.load()
        paths = cfg['mouth_frames']['A']
        with Image.open(args.portrait_a) as original:
            original.save(paths[0])
            frame = original.copy()
            # A subtle edit below the content threshold can influence nearby estimates.
            box = (114, 77, 127, 83)
            frame.paste(ImageChops.add(frame.crop(box), Image.new('RGB', (13, 6), (12, 4, 0))), box)
            frame.save(paths[1])
        base, _, frames = read_portrait(args.portrait_a, self.point, 'A', paths)
        self.assertEqual(frames.patches[0].tobytes(), base.crop(frames.box).tobytes())
        same = np.all(np.asarray(frame) == np.asarray(base)[:, :, :3], axis=2)
        np.testing.assert_array_equal(np.asarray(frames.pose(base, 1))[same], np.asarray(base)[same])

    def test_sparse_tone_samples_fall_back_to_their_mean(self):
        base = Image.new('RGBA', (240, 160), (110, 120, 130, 255))
        outer, area, ring, _, _ = _frame_regions(base, self.point)
        base = base.crop(outer)
        frame = Image.new('RGBA', base.size, (180, 160, 165, 255))
        # Only a sliver on the left is usable. Its mean corrects the opposite
        # side, which is beyond the support of the truncated Gaussian.
        frame.paste((117, 123, 128, 255), (0, 0, 7, frame.height))
        with np.errstate(divide='raise', invalid='raise'):
            corrected, scores = _tone_match(base, frame, 24, area, ring)
        self.assertEqual(corrected.getpixel((frame.width-5, frame.height//2)), (173, 157, 167))
        self.assertAlmostEqual(scores.tone, 4)

    def test_ring_reports_texture_and_uniform_tint_separately(self):
        args, cfg = self.load()
        base = np.full((160, 240, 3), 128, dtype='uint8')
        Image.fromarray(base).save(args.portrait_a)
        paths = cfg['mouth_frames']['A']
        for path in paths:
            Image.fromarray(base).save(path)
        stripes = base.copy()
        stripes[:, ::2] += 50
        stripes[:, 1::2] -= 50
        Image.fromarray(stripes).save(paths[1])
        Image.fromarray(base + 45).save(paths[2])
        with self.assertRaises(Problems) as cm:
            read_portrait(args.portrait_a, self.point, 'A', paths)
        issues = cm.exception.entries
        self.assertEqual([(p['code'], p['voice'], p['index'], p['measure']) for p in issues],
                         [('mouth_frame_misaligned', 'A', 1, 'residual'),
                          ('mouth_frame_misaligned', 'A', 2, 'tone')])
        self.assertGreater(issues[0]['value'], MAX_RING_RESIDUAL)
        self.assertGreater(issues[1]['value'], MAX_RING_TONE)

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
        self.assertEqual(frames.scores, [RingScores(0, 0)]*4)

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
        self.assertEqual(issues[-1]['measure'], 'residual')
        self.assertGreater(issues[-1]['value'], MAX_RING_RESIDUAL)
        self.assertFalse((args.output/'hosts-check.png').exists())

    def test_frame_fit_schema_and_declaring_rules(self):
        self.show['mouth_frame_fit'] = {'B': {'radii': [1.2, 0.9], 'center_y': 0.2, 'max_tone': 20, 'max_residual': 5}}
        self.assertEqual(self.load()[1]['mouth_frame_fit'], self.show['mouth_frame_fit'])
        for fit in ({}, {'C': {'max_tone': 20}}, {'A': {}}, {'A': {'radii': [1]}}, {'A': {'radii': [0, 1]}},
                    {'A': {'radii': [1, 4]}}, {'A': {'center_y': 1.5}}, {'A': {'max_tone': True}},
                    {'A': {'max_residual': 0}}, {'A': {'limit': 3}}, {'A': [1, 2]},
                    {'A': {'max_tone': 10**310}}, {'A': {'radii': [1, 10**310]}}, {'A': {'center_y': -10**310}}):
            self.show['mouth_frame_fit'] = fit
            with self.subTest(fit=fit), self.assertRaisesRegex(Problems, 'mouth_frame_fit'):
                self.load()
        self.show['mouth_frame_fit'] = {'A': {'max_tone': 20}}
        self.episode['mouth_frame_fit'] = {'A': {'max_tone': 20}}
        with self.assertRaisesRegex(Problems, 'both show and episode'):
            self.load()
        del self.episode['mouth_frame_fit'], self.show['mouth_frames']['A']
        with self.assertRaisesRegex(Problems, r'mouth_frame_fit\.A requires mouth_frames\.A'):
            self.load()

    def test_frame_fit_radii_and_centre_move_the_composited_region(self):
        args, cfg = self.load()
        paths = cfg['mouth_frames']['A']
        with Image.open(paths[1]) as source:
            frame = source.copy()
        # Outside the default ellipse and its ring, inside the core of a wider one.
        frame.putpixel((148, 82), (255, 255, 255))
        frame.save(paths[1])
        original, _, default = read_portrait(args.portrait_a, self.point, 'A', paths)
        self.assertEqual(default.pose(original, 1).getpixel((148, 82)), original.getpixel((148, 82)))
        self.assertEqual(default.fit, FrameFit())
        fit = FrameFit(radii=(1.5, 1.2), center_y=0.0)
        _, _, wide = read_portrait(args.portrait_a, self.point, 'A', paths, fit)
        posed = wide.pose(original, 1)
        self.assertEqual(posed.getpixel((148, 82)), (255, 255, 255, 255))
        y, x = np.ogrid[:160, :240]
        outside = ((x+.5-120)/36)**2 + ((y+.5-80)/28.8)**2 >= 1
        np.testing.assert_array_equal(np.asarray(posed)[outside], np.asarray(original)[outside])
        self.assertEqual(wide.fit, fit)
        self.assertIn('defaults', FrameFit().describe())
        # An eight-pixel lip width still composites with the defaults, but not through a sliver.
        small = Image.new('RGBA', (80, 60), (200, 150, 120, 255))
        mask = _frame_regions(small, (.5, .5, .1))[4]
        self.assertEqual(mask.getextrema(), (0, 255))
        with self.assertRaisesRegex(ValueError, 'too small'):
            _frame_regions(small, (.5, .5, .1), FrameFit(radii=(0.95, 0.055), center_y=0.0))
        self.assertIn('show override: radii, center_y', fit.describe())

    def test_frame_fit_limits_replace_the_defaults(self):
        args, cfg = self.load()
        base = np.full((160, 240, 3), 128, dtype='uint8')
        Image.fromarray(base).save(args.portrait_a)
        paths = cfg['mouth_frames']['A']
        for path in paths:
            Image.fromarray(base).save(path)
        grain = base.copy()
        grain[:, ::2] += 2
        grain[:, 1::2] -= 2
        Image.fromarray(grain).save(paths[1])
        Image.fromarray(base + 20).save(paths[2])
        with self.assertRaises(Problems) as cm:
            read_portrait(args.portrait_a, self.point, 'A', paths)
        self.assertEqual([(p['index'], p['measure'], p['limit']) for p in cm.exception.entries],
                         [(2, 'tone', MAX_RING_TONE)])
        # A non-strict read keeps the composited poses and hands the problem to the caller.
        _, _, kept = read_portrait(args.portrait_a, self.point, 'A', paths, strict=False)
        self.assertEqual(len(kept.patches), 4)
        self.assertEqual(kept.issues, cm.exception.entries)
        _, _, frames = read_portrait(args.portrait_a, self.point, 'A', paths, FrameFit(max_tone=25))
        self.assertAlmostEqual(frames.scores[2].tone, 20)
        with self.assertRaises(Problems) as cm:
            read_portrait(args.portrait_a, self.point, 'A', paths, FrameFit(max_tone=25, max_residual=1))
        self.assertEqual([(p['code'], p['index'], p['measure'], p['limit']) for p in cm.exception.entries],
                         [('mouth_frame_misaligned', 1, 'residual', 1)])

    def test_show_fit_reaches_the_shot_and_legacy_renderers(self):
        with Image.open(self.shared/'A.png') as original:
            Image.fromarray(np.asarray(original) + 20).save(self.shared/'A_2.png')
        args, cfg = self.load()
        args.output.mkdir()
        issues = []
        ShotRenderer(args, cfg, self.font, [], [], [], states([], 1), {}, (0, 1), issues)
        self.assertEqual([(p['code'], p['voice'], p['index'], p['measure']) for p in issues],
                         [('mouth_frame_misaligned', 'A', 2, 'tone')])
        # The run is blocked, but the sheet exists so the pose can be judged before any limit changes.
        with Image.open(args.output/'hosts-check.png') as sheet:
            self.assertGreater(sheet.height, 2*(layout.DIAMETER+50))
        (args.output/'hosts-check.png').unlink()
        self.show['mouth_frame_fit'] = {'A': {'max_tone': 25}}
        args, cfg = self.load()
        issues = []
        ShotRenderer(args, cfg, self.font, [], [], [], states([], 1), {}, (0, 1), issues)
        self.assertEqual(issues, [])
        turns = [dict(start=0, end=7, speaker='A')]
        legacy = dict(mouth_motion=cfg['mouth_motion'], mouth_frames=cfg['mouth_frames'])
        with self.assertRaisesRegex(Problems, 'ring tone'):
            Renderer(args.portrait_a, args.portrait_b, self.font, 'Show', turns, [], [], **legacy)
        Renderer(args.portrait_a, args.portrait_b, self.font, 'Show', turns, [], [], **legacy,
                 mouth_frame_fit=cfg['mouth_frame_fit'])

    def test_full_frame_view_needs_landscape_portraits_with_face_and_mouth_in_view(self):
        del self.show['mouth_frames']
        args, cfg = self.load()
        args.output.mkdir()

        def problems(cfg):
            issues = []
            ShotRenderer(args, cfg, self.font, [], [], [], states([], 1), {}, (0, 1), issues)
            return [(p['code'], p.get('voice'), p.get('part')) for p in issues]

        self.assertEqual(problems(cfg), [])
        # The centred 16:9 area of a 240 x 160 portrait spans rows 12.5 to 147.5.
        low_mouth = dict(cfg, mouth_motion={'A': [.5, .9, .10], 'B': self.point})
        self.assertEqual(problems(low_mouth), [('host_outside_view', 'A', 'mouth')])
        high_face = dict(cfg, hosts={'face': {'A': [.5, .5, .25], 'B': [.5, .04, .02]}})
        self.assertEqual(problems(high_face), [('host_outside_view', 'B', 'face')])
        for size in ((160, 240), (200, 200)):
            Image.new('RGB', size, '#d0a080').save(args.portrait_a)
            with self.subTest(size=size):
                self.assertEqual(problems(dict(cfg, mouth_motion={'B': self.point})),
                                 [('portrait_not_landscape', 'A', None)])
        # A studio image replaces the full-frame portrait view, so nothing is cropped.
        Image.new('RGB', (128, 72), '#405060').save(self.shared/'studio.png')
        args.studio_wide = self.shared/'studio.png'
        self.assertEqual(problems(dict(cfg, mouth_motion={'B': self.point})), [])
        # That holds for a configured studio that fails to decode: only the studio is reported.
        args.studio_wide.write_bytes(b'not an image')
        self.assertEqual(problems(dict(cfg, mouth_motion={'B': self.point})), [('invalid_image', None, None)])
        # The cover fit crops a 160 x 120 portrait at exactly row 15, without rounding.
        args.studio_wide = None
        Image.new('RGB', (160, 120), '#d0a080').save(args.portrait_a)
        for row, expected in ((14, [('host_outside_view', 'A', 'mouth')]), (15, [])):
            with self.subTest(mouth_top=row):
                motion = {'A': [.5, (row+12.5)/120, .2], 'B': self.point}
                self.assertEqual(problems(dict(cfg, mouth_motion=motion)), expected)
        # A face centre exactly on the crop edge is inside it; the edge is not an exact float.
        Image.new('RGB', (848, 636), '#d0a080').save(args.portrait_a)
        edge = dict(cfg, mouth_motion={'B': self.point},
                    hosts={'face': {'A': [.5, .125, .08], 'B': [.5, .5, .25]}})
        self.assertEqual(problems(edge), [])

    def test_fit_must_reach_visible_pixels_and_names_the_voice(self):
        portrait = Image.new('RGBA', (240, 160))
        portrait.paste((200, 150, 120, 255), (0, 0, 240, 94))
        path = self.shared/'margin.png'
        portrait.save(path)
        for fit, message in (
            # The opaque core lies wholly in the transparent margin below row 93.
            (FrameFit(radii=(0.95, 0.2), center_y=1.0), 'covers no visible portrait pixel fully'),
            # Only the ring reaches the portrait; the ellipse ends exactly at its top edge.
            (FrameFit(radii=(0.95, 0.5), center_y=-1.0), 'falls outside the portrait'),
        ):
            point = (.5, .5, .1) if fit.center_y > 0 else (.5, .075, .1)
            with self.subTest(fit=fit), self.assertRaisesRegex(
                    ValueError, rf'mouth_frames\.A: Mouth frame ellipse {message}.*mouth_frame_fit\.A'):
                read_portrait(path, point, 'A', [path]*4, fit)
        with self.assertRaisesRegex(ValueError, 'falls outside the portrait'):
            _frame_regions(portrait, (.5, .075, .1), FrameFit(radii=(0.95, 0.5), center_y=-1.0))
        # A ring that only covers transparent pixels cannot check anything.
        island = Image.new('RGBA', (240, 160))
        island.paste((200, 150, 120, 255), (100, 68, 140, 94))
        island.save(path)
        with self.assertRaisesRegex(ValueError, 'ring covers no visible portrait pixel'):
            read_portrait(path, (.5, .5, .1), 'A', [path]*4, FrameFit(radii=(1.5, 1.2), center_y=0.0))

    def test_studio_view_shows_each_pose_from_the_source_portrait(self):
        # With a studio image, a tall portrait is allowed and its mouth lies outside the 16:9 cover crop.
        base = Image.new('RGB', (160, 320), '#d0a080')
        draw = ImageDraw.Draw(base)
        for x in range(0, 160, 8):
            draw.rectangle((x, 0, x+2, 319), fill='#384c53')
        base.save(self.shared/'A.png')
        for i in range(4):
            frame = np.array(base, dtype=int)
            frame[49:58, 72:89] = self.color('A', i)
            if i == 2:
                frame += 20
            Image.fromarray(frame.astype('uint8')).save(self.shared/f'A_{i}.png')
        Image.new('RGB', (128, 72), '#405060').save(self.shared/'studio.png')
        self.show.update(studio_wide='studio.png', mouth_motion={'A': [.5, .16, .15], 'B': self.point},
                         hosts={'face': {'A': [.5, .2, .25], 'B': [.5, .5, .25]}})
        args, cfg = self.load()
        args.output.mkdir()
        issues = []
        ShotRenderer(args, cfg, self.font, [], [], [], states([], 1), {}, (0, 1), issues)
        self.assertEqual([(p['code'], p['voice'], p['index'], p['measure']) for p in issues],
                         [('mouth_frame_misaligned', 'A', 2, 'tone')])
        with Image.open(args.output/'hosts-check.png') as sheet:
            seen = {color for _, color in sheet.convert('RGB').getcolors(sheet.width*sheet.height)}
        for i in (0, 1, 3):
            self.assertIn(self.color('A', i), seen)
        # The rejected pose is there too, with its colour cast removed.
        self.assertTrue(any(max(abs(a-b) for a, b in zip(color, self.color('A', 2))) <= 1 for color in seen))

    def test_studio_sample_keeps_a_thin_patch_visible(self):
        pose = Image.new('RGBA', (1200, 600), (200, 150, 120, 255))
        self.assertEqual(_source_sample(pose, (300, 300, 900, 301)).size, (240, 1))
        self.assertEqual(_source_sample(pose, (300, 100, 301, 500)).size, (1, 240))
        self.assertEqual(_source_sample(pose, (300, 100, 500, 200)).size, (200, 100))
        # The full-frame row shrinks a large portrait too. A one-row patch must not round away there.
        large = Image.new('RGBA', (2400, 1200))
        bounds = (0, 0, 2400, 1200)
        for row in range(600, 606):
            with self.subTest(row=row):
                l, t, r, b = _cover_mouth_box(large, bounds, SimpleNamespace(box=(900, row, 1500, row+1)))
                self.assertEqual((r-l, b-t), (360, 1))
        self.assertIsNone(_cover_mouth_box(large, bounds, SimpleNamespace(box=(0, 600, 100, 640))))
        # The kept pixel is the one that holds the patch. Source row 1438 of a 5120 x 2880 portrait
        # projects to [359.5, 359.75), which is output row 359 although both ends round to 360.
        huge = SimpleNamespace(width=5120, height=2880)
        bounds = (0, 0, 5120, 2880)
        self.assertEqual(_cover_mouth_box(huge, bounds, SimpleNamespace(box=(2000, 1438, 3000, 1439)))[1::2], (359, 360))
        self.assertEqual(_cover_mouth_box(huge, bounds, SimpleNamespace(box=(2558, 1000, 2559, 1800)))[0::2], (639, 640))
        for size in ((5120, 2880), (2560, 1440), (3840, 2160)):
            scale = 1280/size[0]
            frame = SimpleNamespace(width=size[0], height=size[1])
            for start in range(size[1]//2-30, size[1]//2+30):
                with self.subTest(size=size, start=start):
                    middle = (start+.5)*scale
                    _, top, _, bottom = _cover_mouth_box(frame, (0, 0, *size), SimpleNamespace(box=(1000, start, 2000, start+1)))
                    self.assertEqual(bottom-top, 1)
                    self.assertTrue(top <= middle < bottom)
                    left, _, right, _ = _cover_mouth_box(frame, (0, 0, *size), SimpleNamespace(box=(start, 500, start+1, 900)))
                    self.assertEqual(right-left, 1)
                    self.assertTrue(left <= middle < right)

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
