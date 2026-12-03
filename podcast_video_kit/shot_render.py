"""Shot-mode portrait preparation, window preflight and Pillow compositor."""
from bisect import bisect_right
from io import BytesIO
from math import ceil

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageOps

from . import shot_layout as layout
from .mouth import Mouth, POSE_COUNT, mouth_level
from .problems import problem
from .render import _ACCENT, _SILENCE_RMS, _Timeline, _gradient
from .shots import TEXT_CARDS


def face_box(image, point):
    x, y, radius = point
    cx, cy, r = x*image.width, y*image.height, radius*image.width
    box = (cx-r, cy-r, cx+r, cy+r)
    if (min(box[:2]) < -1e-8 or box[2] > image.width+1e-8 or box[3] > image.height+1e-8
            or 2*r < 1):
        raise ValueError('Face circle must fit inside the EXIF-oriented image')
    return tuple(max(0, v) for v in box)


def wide_portrait(pose, box):
    """Show the calibrated host and shoulders even when a portrait contains a listener."""
    l, t, r, b = box
    ratio = layout.WIDE_SIZE[0] / layout.WIDE_SIZE[1]
    width = min((r-l)*layout.WIDE_FACE_SCALE, pose.width, pose.height*ratio)
    height = width/ratio
    x = max(0, min(pose.width-width, (l+r-width)/2))
    y = max(0, min(pose.height-height, (t+b-height)/2 + (b-t)*layout.WIDE_LOWER_SHIFT))
    panel = pose.resize(layout.WIDE_SIZE, Image.Resampling.LANCZOS, box=(x,y,x+width,y+height))
    mask = Image.new('L', panel.size)
    ImageDraw.Draw(mask).rounded_rectangle((0,0,panel.width-1,panel.height-1), layout.WIDE_RADIUS, fill=255)
    panel.putalpha(ImageChops.multiply(mask, panel.getchannel('A')))
    return panel


def oriented(path):
    with Image.open(path) as src:
        return ImageOps.exif_transpose(src).convert('RGBA')


class Hosts:
    def __init__(self, args, cfg, issues):
        self.order = cfg['hosts'].get('order', ['A', 'B'])
        self.accents = _ACCENT | cfg['hosts'].get('accent', {})
        self.circle, self.idle, self.wide = {}, {}, {}
        self.studio = None
        self.background = _gradient(layout.SIZE, layout.GRADIENT_TOP, layout.GRADIENT_BOTTOM)
        if args.studio_wide:
            try:
                self.studio = ImageOps.fit(oriented(args.studio_wide).convert('RGB'), layout.SIZE)
                self.background = ImageEnhance.Brightness(
                    self.studio.filter(ImageFilter.GaussianBlur(layout.BLUR))).enhance(layout.BRIGHTNESS)
            except (OSError, ValueError, Image.DecompressionBombError) as exc:
                issues.append(problem('invalid_image', f'studio_wide: {exc}'))
        d = layout.DIAMETER
        self.mask = Image.new('L', (d, d))
        ImageDraw.Draw(self.mask).ellipse((0, 0, d-1, d-1), fill=255)
        check = Image.new('RGB', (2*d+80, 2*(d+50)), '#262322')
        for slot, speaker in enumerate(self.order):
            try:
                self.prepare(speaker, getattr(args, 'portrait_'+speaker.lower()),
                             cfg['hosts']['face'][speaker], cfg.get('mouth_motion', {}).get(speaker),
                             check, slot)
            except (OSError, ValueError, Image.DecompressionBombError) as exc:
                issues.append(problem('invalid_portrait', f'Portrait {speaker}: {exc}'))
        if len(self.wide) == 2:
            check.save(args.output/'hosts-check.png')

    def prepare(self, speaker, path, face, motion, check, slot):
        image = oriented(path)
        bounds = image.getbbox()
        if bounds is None:
            raise ValueError('Portrait is fully transparent')
        box = face_box(image, face)
        mouth = Mouth.locate(image, bounds, motion, speaker) if motion else None
        cropped = image.crop(bounds)
        circles, wides = [], []
        d = layout.DIAMETER
        for level in range(POSE_COUNT if mouth else 1):
            pose = image.copy()
            if level:
                pose.paste(mouth.pose(cropped, level), bounds[:2])
            tile = pose.resize((d, d), Image.Resampling.LANCZOS, box=box)
            matte = Image.new('RGB', tile.size, layout.MUTED)
            matte.paste(tile, mask=tile.getchannel('A'))
            circles.append(matte)
            if self.studio is None:
                wides.append(wide_portrait(pose, box))
        self.circle[speaker] = circles
        self.wide[speaker] = wides
        self.idle[speaker] = ImageEnhance.Brightness(circles[0]).enhance(layout.DIM)
        # Original landmarks include transparent margins, exactly as used by face_box and Mouth.
        draw = ImageDraw.Draw(image)
        weight = max(1, round(image.width/100))
        draw.ellipse(box, outline=self.accents[speaker], width=weight)
        if mouth:
            l, t, r, b = mouth.box
            draw.rectangle((bounds[0]+l, bounds[1]+t, bounds[0]+r, bounds[1]+b),
                           outline='#ffdf57', width=weight)
        original = ImageOps.contain(image, (d, d))
        y = slot*(d+50)+28
        check.paste(original, (12+(d-original.width)//2, y+(d-original.height)//2), original)
        check.paste(circles[0], (d+46, y), self.mask)
        ImageDraw.Draw(check).text((12, y-20), f'Voice {speaker}   |   landmarks and screen crop', fill='white')

    def draw(self, material, active, level):
        if material is None and self.studio is not None:
            return self.studio.copy()
        frame = self.background.copy() if material is None else material.copy()
        for slot, speaker in enumerate(self.order):
            live = speaker == active
            poses = self.circle[speaker] if material is not None else self.wide[speaker]
            pose = poses[min(level if live else 0, len(poses)-1)]
            x, y = layout.CENTRES[slot]
            if material is None:
                center = (2*slot+1)*layout.SIZE[0]//4
                frame.paste(pose, (center-pose.width//2, layout.WIDE_TOP), pose)
            else:
                radius = layout.DIAMETER//2
                if live:
                    ImageDraw.Draw(frame).ellipse(layout.circle_box((x,y), radius+layout.RING),
                                                  fill=self.accents[speaker])
                else:
                    pose = self.idle[speaker]
                frame.paste(pose, (x-radius, y-radius), self.mask)
        return frame


class ShotRenderer:
    def __init__(self, args, cfg, font, turns, cues, unmatched, states, outputs, window, issues):
        self.states = states
        self.starts = [s['start'] for s in states]
        self.turns = _Timeline.build('turns', turns)
        self.cues = _Timeline.build('cues', cues)
        self.unmatched = _Timeline.build('unmatched words', unmatched)
        invalid_hosts = any(p['code'] != 'unknown_key' and p.get('field') in ('hosts', 'mouth_motion')
                            for p in issues)
        self.hosts = None if invalid_hosts else Hosts(args, cfg, issues)
        self.material = layout.Material(font, args.code_font, cfg, outputs)
        for field, load in [('font', self.material._font), ('code_font', self.material.mono)]:
            try:
                load(layout.CODE_MIN)
            except (OSError, ValueError) as exc:
                issues.append(problem('invalid_font', f'{field}: {exc}', field=field))
        self.visible = []
        self.cards = {}
        self.caption_text = {}
        self.last_card = (None, None)
        self.card_base = self.hosts.background.copy() if self.hosts else Image.new('RGB', layout.SIZE)
        shadow = Image.new('RGBA', layout.SIZE)
        left, top, right, bottom = layout.CARD
        dy = layout.SHADOW_OFFSET
        ImageDraw.Draw(shadow).rounded_rectangle((left, top+dy, right, bottom+dy), layout.RADIUS, fill=layout.SHADOW_FILL)
        shadow = shadow.filter(ImageFilter.GaussianBlur(layout.SHADOW_BLUR))
        self.card_base.paste(shadow, mask=shadow.getchannel('A'))
        ImageDraw.Draw(self.card_base).rounded_rectangle(layout.CARD, layout.RADIUS, fill=layout.PAPER)

        font_errors = {p['field'] for p in issues if p['code'] == 'invalid_font'}
        a, b = window
        for i, state in enumerate(states):
            start, end = state['start'], state['end']
            if start < b and a < end:
                self.visible.append((i, max(a, start)))
            # Include incoming material actually visible during a crossfade.
            if i and self.is_host(i-1) and not self.is_host(i):
                start -= min(layout.FADE, start - states[i-1]['start'])
            if start >= b or end <= a or self.is_host(i):
                continue
            where = dict(shot=state['shot'], step=state['step'], **state['anchor'])
            if state['visual']['type'] in TEXT_CARDS:
                issues.append(problem('not_implemented', f"Shot {state['shot']} uses {state['visual']['type']}", **where))
                continue
            # A failed evaluation was already reported with its source anchor.
            name = state['actions'].get('swap_snippet', state['visual'].get('snippet'))
            if state['visual']['type'] == 'trace' and name not in outputs:
                continue
            if font_errors:
                continue
            try:
                layer = self.material.layer(state)
                hidden = layout.occlusion(layer)
                if hidden:
                    issues.append(problem('occlusion', 'Material pixels intersect a host circle', bbox=hidden, **where))
                # Keep compressed card content, not a full RGB frame per step.
                image = BytesIO()
                layer.crop(layout.CARD).save(image, 'PNG', compress_level=1)
                self.cards[i] = image.getvalue()
            except (ValueError, OSError) as exc:
                issues.append(problem('card_overflow', exc, bbox=layout.CARD, **where))
        x, y, r, bottom = layout.CAPTION
        for i, cue in enumerate(self.cues.rows):
            if 'font' not in font_errors and a < cue['end'] and cue['start'] < b:
                try:
                    self.caption_text[i] = self.material._fit(cue['text'], r-x-2*layout.CAPTION_PAD_X, bottom-y-2*layout.CAPTION_PAD_Y,
                        layout.CAPTION_SIZE, layout.CAPTION_MIN, 'Caption', 2, preserve_spacing=True)
                except (OSError, ValueError) as exc:
                    issues.append(problem('caption_overflow', f'Caption {i+1}: {exc}', time=cue['start'],
                                          bbox=layout.CAPTION))

    def is_host(self, i):
        return self.states[i]['visual']['type'] == 'hosts'

    def view(self, i, active, level):
        if self.is_host(i):
            return self.hosts.draw(None, active, level)
        if self.last_card[0] != i:
            frame = self.card_base.copy()
            with Image.open(BytesIO(self.cards[i])) as ink:
                # Preserve the rounded paper corners of the base.
                frame.paste(ink, layout.CARD[:2], layout.card_mask().crop(layout.CARD))
            self.last_card = (i, frame)
        return self.hosts.draw(self.last_card[1], active, level)

    def at(self, time, rms=0):
        i = bisect_right(self.starts, time)-1
        turn = self.turns.at(time)
        active = self.turns.rows[turn]['speaker'] if turn >= 0 and self.unmatched.at(time) < 0 else ''
        level = mouth_level(rms, _SILENCE_RMS)
        frame = self.view(i, active, level)
        state = self.states[i]
        if i+1 < len(self.states) and self.is_host(i) != self.is_host(i+1):
            fade = min(layout.FADE, state['end']-state['start'])
            mix = 1 - (state['end']-time)/fade
            if mix > 0:
                frame = Image.blend(frame, self.view(i+1, active, level), mix)
        cue = self.cues.at(time)
        if cue >= 0:
            x, y, right, bottom = layout.CAPTION
            draw = ImageDraw.Draw(frame, 'RGBA')
            draw.rounded_rectangle(layout.CAPTION, layout.CAPTION_RADIUS, fill=layout.CAPTION_FILL)
            text = self.caption_text[cue]
            text.draw(draw, (x+layout.CAPTION_PAD_X, (bottom+y-text.height)//2), layout.CAPTION_INK)
        return frame

    def storyboard(self, out):
        tile_w, tile_h, label_h = layout.TILE_WIDTH, layout.TILE_HEIGHT, layout.TILE_LABEL_HEIGHT
        cols = min(3, len(self.visible))
        sheet = Image.new('RGB', (cols*tile_w, ceil(len(self.visible)/cols)*(tile_h+label_h)), '#262322')
        draw = ImageDraw.Draw(sheet)
        for k, (i, time) in enumerate(self.visible):
            state = self.states[i]
            frame = self.at(time)
            frame.save(out/f'state-{k+1:04d}.png')
            x, y = (k%cols)*tile_w, (k//cols)*(tile_h+label_h)
            sheet.paste(frame.resize((tile_w,tile_h), Image.Resampling.LANCZOS), (x,y))
            anchor = state['anchor']
            turn = anchor.get('turn', self.turns.at(time)+1)
            label = f"Shot {state['shot']}  Step {state['step']}  Turn {turn}  Anchor {anchor['time']:.3f}s"
            if time != anchor['time']:
                label += f"  View {time:.3f}s"
            draw.text((x+8,y+tile_h+8), label, fill='white')
        sheet.save(out/'storyboard.png')
