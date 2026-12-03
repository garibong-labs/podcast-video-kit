"""Shot-mode portrait preparation, window preflight and Pillow compositor."""
from bisect import bisect_right
from io import BytesIO
from math import ceil, floor

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from . import shot_layout as layout
from .mouth import POSE_COUNT, mouth_level, parse_mouth_frame_fit, read_portrait
from .problems import Problems, problem
from .script_captions import merge_short_cues
from .render import _ACCENT, _SILENCE_RMS, _Timeline, _gradient


def face_box(image, point):
    x, y, radius = point
    cx, cy, r = x*image.width, y*image.height, radius*image.width
    box = (cx-r, cy-r, cx+r, cy+r)
    if (min(box[:2]) < -1e-8 or box[2] > image.width+1e-8 or box[3] > image.height+1e-8
            or 2*r < 1):
        raise ValueError('Face circle must fit inside the EXIF-oriented image')
    return tuple(max(0, v) for v in box)


def oriented(path):
    with Image.open(path) as src:
        return ImageOps.exif_transpose(src).convert('RGBA')


def visible_box(size):
    """Source rectangle that the centred full-frame cover fit keeps."""
    width, height = size
    scale = max(layout.SIZE[0]/width, layout.SIZE[1]/height)
    w, h = layout.SIZE[0]/scale, layout.SIZE[1]/scale
    return (width-w)/2, (height-h)/2, (width+w)/2, (height+h)/2


def _view_problems(speaker, image, bounds, face, mouth):
    """Reject portraits whose face or mouth the full-frame hosts view would crop away."""
    if image.width <= image.height:
        return [problem('portrait_not_landscape',
                        f'Portrait {speaker}: {image.width} x {image.height} is not landscape. '
                        'The full-frame hosts view fills 16:9 and crops the rest', voice=speaker)]
    left, top, right, bottom = visible_box(image.size)
    # The cover fit crops at these fractional source coordinates without rounding them.
    # The allowance only absorbs floating-point error in computing them.
    eps = 1e-6
    issues = []
    x, y = face[0]*image.width, face[1]*image.height
    if not (left-eps <= x <= right+eps and top-eps <= y <= bottom+eps):
        issues.append(problem('host_outside_view', f'Portrait {speaker}: the face circle centre is outside '
                              'the centred 16:9 area shown in the full-frame hosts view', voice=speaker, part='face'))
    if mouth is not None:
        l, t, r, b = (mouth.box[0]+bounds[0], mouth.box[1]+bounds[1], mouth.box[2]+bounds[0], mouth.box[3]+bounds[1])
        if l < left-eps or t < top-eps or r > right+eps or b > bottom+eps:
            issues.append(problem('host_outside_view', f'Portrait {speaker}: the mouth area is outside '
                                  'the centred 16:9 area shown in the full-frame hosts view',
                                  voice=speaker, part='mouth'))
    return issues


def _cover_mouth_box(image, bounds, mouth):
    """Visible part of the source mouth box after the centered full-frame cover fit."""
    w, h = layout.SIZE
    scale = max(w/image.width, h/image.height)
    dx = (w-image.width*scale)/2 + bounds[0]*scale
    dy = (h-image.height*scale)/2 + bounds[1]*scale
    l, t, r, b = mouth.box

    def span(low, high, size):
        start, end = max(0, round(low)), min(size, round(high))
        # A patch thinner than one output pixel can round to nothing. Keep the pixel that holds its midpoint.
        if start == end and 0 <= (middle := (low+high)/2) < size:
            start = floor(middle)
            end = start+1
        return start, end

    left, right = span(l*scale+dx, r*scale+dx, w)
    top, bottom = span(t*scale+dy, b*scale+dy, h)
    if left < right and top < bottom:
        return left, top, right, bottom
    return None


SAMPLE_MAX = 240


def _source_sample(pose, box):
    """The composited mouth from the source portrait on the matte, reduced to fit the sheet."""
    crop = pose.crop(box)
    sample = Image.new('RGB', crop.size, layout.MUTED)
    sample.paste(crop, mask=crop.getchannel('A'))
    if (longest := max(sample.size)) > SAMPLE_MAX:
        # Keep a thin patch at least one pixel across instead of rounding it away.
        size = tuple(max(1, round(side*SAMPLE_MAX/longest)) for side in sample.size)
        sample = sample.resize(size, Image.Resampling.LANCZOS)
    return sample


def _inspection_row(speaker, samples, scores, fit, full_frame=True):
    font = ImageFont.load_default()

    def score(name, value, limit):
        return f'{name} {value:.2f}' + (f' > {limit:g}' if value > limit else '')

    labels = [f'{i}   {score("tone", s.tone, fit.max_tone)}   {score("residual", s.residual, fit.max_residual)}'
              for i, s in enumerate(scores)]
    settings = fit.describe()
    width = 12 + max([ceil(font.getlength(label)) for label in labels]
                     + [img.width for img in samples if img is not None])
    height = max((img.height for img in samples if img is not None), default=20)
    row = Image.new('RGB', (max(width*POSE_COUNT, ceil(font.getlength(settings)))+24, height+82), '#262322')
    draw = ImageDraw.Draw(row)
    view = 'mouth at full hosts-view scale' if full_frame else 'mouth in the source portrait (studio view)'
    draw.text((12, 6), f'Voice {speaker}   |   {view}', fill='white')
    # The effective ellipse and limits, so an override is visible to the person approving the frames.
    draw.text((12, 24), settings, fill='white', font=font)
    for index, (sample, label) in enumerate(zip(samples, labels)):
        x = 12+index*width
        if sample is None:
            draw.text((x, 48), 'Outside view', fill='white')
        else:
            row.paste(sample, (x, 46))
        draw.text((x, height+52), label, fill='white', font=font)
    return row


class Hosts:
    def __init__(self, args, cfg, issues):
        self.order = cfg['hosts'].get('order', ['A', 'B'])
        self.accents = _ACCENT | cfg['hosts'].get('accent', {})
        self.circle, self.idle, self.wide = {}, {}, {}
        self.studio = None
        # With a studio image configured, portraits never fill the frame, even if that image fails to decode.
        self.full_frame = not args.studio_wide
        self.frame_issues = []
        self.background = _gradient(layout.SIZE, layout.GRADIENT_TOP, layout.GRADIENT_BOTTOM)
        if args.studio_wide:
            try:
                self.studio = ImageOps.fit(oriented(args.studio_wide).convert('RGB'), layout.SIZE)
            except (OSError, ValueError, Image.DecompressionBombError) as exc:
                issues.append(problem('invalid_image', f'studio_wide: {exc}'))
        d = layout.DIAMETER
        self.mask = Image.new('L', (d, d))
        ImageDraw.Draw(self.mask).ellipse((0, 0, d-1, d-1), fill=255)
        check = Image.new('RGB', (2*d+80, 2*(d+50)), '#262322')
        frame_rows = []
        fits = parse_mouth_frame_fit(cfg['mouth_frame_fit']) if 'mouth_frame_fit' in cfg else {}
        for slot, speaker in enumerate(self.order):
            try:
                row = self.prepare(speaker, getattr(args, 'portrait_'+speaker.lower()),
                                   cfg['hosts']['face'][speaker], cfg.get('mouth_motion', {}).get(speaker),
                                   cfg.get('mouth_frames', {}).get(speaker), fits.get(speaker), check, slot)
                if row is not None:
                    frame_rows.append(row)
            except Problems as exc:
                issues.extend(exc.entries)
            except (OSError, ValueError, Image.DecompressionBombError) as exc:
                issues.append(problem('invalid_portrait', f'Portrait {speaker}: {exc}'))
        if len(self.wide) == 2:
            if frame_rows:
                size = (max(check.width, *(row.width for row in frame_rows)),
                        check.height + sum(row.height for row in frame_rows))
                sheet = Image.new('RGB', size, '#262322')
                sheet.paste(check)
                y = check.height
                for row in frame_rows:
                    sheet.paste(row, (0, y))
                    y += row.height
                check = sheet
            check.save(args.output/'hosts-check.png')
            source = self.studio if self.studio is not None else self.wide[self.order[0]][0]
            self.background = ImageEnhance.Brightness(
                source.filter(ImageFilter.GaussianBlur(layout.BLUR))).enhance(layout.BRIGHTNESS)
        # Poses over a ring limit stay on the sheet for inspection. They still block the render.
        issues.extend(self.frame_issues)

    def prepare(self, speaker, path, face, motion, frames, fit, check, slot):
        image, bounds, mouth = read_portrait(path, motion, speaker, frames, fit, strict=False)
        box = face_box(image, face)
        if self.full_frame and (view_issues := _view_problems(speaker, image, bounds, face, mouth)):
            raise Problems([*(mouth.issues if frames else []), *view_issues])
        if frames:
            self.frame_issues.extend(mouth.issues)
        # A studio image replaces the full-frame portrait, which may then crop the mouth away.
        # Inspect the composited source there, so every pose stays visible on the sheet.
        sample_box = _cover_mouth_box(image, bounds, mouth) if frames and self.full_frame else None
        source_box = tuple(v+bounds[i % 2] for i, v in enumerate(mouth.box)) if frames else None
        samples = []
        cropped = image.crop(bounds)
        circles, wides = [], []
        d = layout.DIAMETER
        for level in range(POSE_COUNT if mouth else 1):
            pose = image.copy()
            if level or frames:
                pose.paste(mouth.pose(cropped, level), bounds[:2])
            tile = pose.resize((d, d), Image.Resampling.LANCZOS, box=box)
            matte = Image.new('RGB', tile.size, layout.MUTED)
            matte.paste(tile, mask=tile.getchannel('A'))
            circles.append(matte)
            if self.studio is None or (frames and self.full_frame):
                cover = ImageOps.fit(pose, layout.SIZE, method=Image.Resampling.LANCZOS)
                wide = self.background.copy()
                wide.paste(cover, mask=cover.getchannel('A'))
                if self.studio is None:
                    wides.append(wide)
            if frames and self.full_frame:
                samples.append(wide.crop(sample_box) if sample_box else None)
            elif frames:
                samples.append(_source_sample(pose, source_box))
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
        if self.full_frame:
            # The part of the portrait that the full-frame hosts view shows.
            draw.rectangle(visible_box(image.size), outline='white', width=weight)
        original = ImageOps.contain(image, (d, d))
        y = slot*(d+50)+28
        check.paste(original, (12+(d-original.width)//2, y+(d-original.height)//2), original)
        check.paste(circles[0], (d+46, y), self.mask)
        ImageDraw.Draw(check).text((12, y-20), f'Voice {speaker}   |   landmarks and screen crop', fill='white')
        if frames:
            return _inspection_row(speaker, samples, mouth.scores, mouth.fit, self.full_frame)

    def draw(self, material, active, level, recent=None):
        if material is None:
            if self.studio is not None:
                return self.studio.copy()
            poses = self.wide[active or recent or self.order[0]]
            return poses[min(level if active else 0, len(poses)-1)].copy()
        frame = material.copy()
        radius = layout.DIAMETER//2
        for speaker, (x, y) in zip(self.order, layout.CENTRES):
            pose = self.idle[speaker]
            if speaker == active:
                poses = self.circle[speaker]
                pose = poses[min(level, len(poses)-1)]
                ImageDraw.Draw(frame).ellipse(layout.circle_box((x,y), radius+layout.RING),
                                              fill=self.accents[speaker])
            frame.paste(pose, (x-radius, y-radius), self.mask)
        return frame


def speaking_intervals(turns, gaps):
    """Subtract unattributed speech so a cut only occurs once the new voice is heard."""
    rows = []
    ends = [g['end'] for g in gaps]
    for turn in turns:
        start, end = turn['start'], turn['end']
        j = bisect_right(ends, start)
        while j < len(gaps) and gaps[j]['start'] < end:
            gap = gaps[j]
            if start < gap['start']:
                rows.append(dict(turn, start=start, end=gap['start']))
            start = max(start, gap['end'])
            j += 1
        if start < end:
            rows.append(dict(turn, start=start))
    return rows


def caption_regions(states, studio):
    regions = []
    for i, state in enumerate(states):
        start, end = state['start'], state['end']
        if not studio and state['visual']['type'] == 'hosts':
            wide_end = end
            if i+1 < len(states) and states[i+1]['visual']['type'] != 'hosts':
                wide_end = max(start, end-layout.FADE)
            if start < wide_end:
                regions.append(dict(start=start, end=wide_end, box=layout.HOST_CAPTION))
            start = wide_end
        if start < end:
            regions.append(dict(start=start, end=end, box=layout.CAPTION))
    return _Timeline.build('caption boxes', regions)


def cue_boxes(regions, start, end):
    """All caption geometries this interval occupies, including crossfades."""
    i = regions.at(start)
    boxes = set()
    while 0 <= i < len(regions.rows) and regions.starts[i] < end:
        boxes.add(regions.rows[i]['box'])
        i += 1
    return boxes


def finalize_captions(cues, font, regions):
    fitter = layout.CaptionFitter(font)

    def fits(text, start, end, speaker):
        try:
            if regions is None:
                # Script captions in the original studio use its wider overlay.
                fitter._fit(text, 976 if speaker else 1104, 132, 36, 19, 'Caption', 2,
                            preserve_spacing=True)
            else:
                for box in cue_boxes(regions, start, end):
                    fitter.fit_caption(text, box)
        except (OSError, ValueError):
            return False
        return True

    return merge_short_cues(cues, fits)


class ShotRenderer:
    def __init__(self, args, cfg, font, turns, cues, unmatched, states, outputs, window, issues, folds=None):
        self.states = states
        self.starts = [s['start'] for s in states]
        timed_turns = [dict(t, number=i) for i,t in enumerate(turns, 1) if t['start'] is not None]
        self.turns = _Timeline.build('turns', timed_turns)
        self.speaking = _Timeline.build('turns', speaking_intervals(timed_turns, unmatched))
        self.cues = _Timeline.build('cues', cues)
        invalid_hosts = any(p['code'] != 'unknown_key'
                            and p.get('field') in ('hosts', 'mouth_motion', 'mouth_frames', 'mouth_frame_fit')
                            for p in issues)
        self.hosts = None if invalid_hosts else Hosts(args, cfg, issues)
        self.material = layout.Material(font, args.code_font, cfg, outputs, folds)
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
        invalid_states = {(p.get('shot'), p.get('step')) for p in issues
                          if p['code'] in ('snippet_error', 'invalid_field')}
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
            # A failed evaluation was already reported with its source anchor.
            name = state['actions'].get('swap_snippet', state['visual'].get('snippet'))
            if state['visual']['type'] == 'trace' and name not in outputs:
                continue
            if 'fold_step' in state['actions'] and (state['shot'], state['step']) in invalid_states:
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
        # A cue that crosses a transition may need both layouts. Fit only
        # widths that will actually appear in this window.
        self.caption_regions = caption_regions(states, args.studio_wide)
        for i, cue in enumerate(self.cues.rows):
            start, end = max(a, cue['start']), min(b, cue['end'])
            if start >= end or 'font' in font_errors:
                continue
            for box in cue_boxes(self.caption_regions, start, end):
                try:
                    self.caption_text[i, box] = self.material.fit_caption(cue['text'], box)
                except (OSError, ValueError) as exc:
                    issues.append(problem('caption_overflow', f'Caption {i+1}: {exc}', time=cue['start'], bbox=box))

    def is_host(self, i):
        return self.states[i]['visual']['type'] == 'hosts'

    def view(self, i, active, level, recent):
        if self.is_host(i):
            return self.hosts.draw(None, active, level, recent)
        if self.last_card[0] != i:
            frame = self.card_base.copy()
            with Image.open(BytesIO(self.cards[i])) as ink:
                # Preserve the rounded paper corners of the base.
                frame.paste(ink, layout.CARD[:2], layout.card_mask().crop(layout.CARD))
            self.last_card = (i, frame)
        return self.hosts.draw(self.last_card[1], active, level)

    def at(self, time, rms=0):
        i = bisect_right(self.starts, time)-1
        last = bisect_right(self.speaking.starts, time)-1
        recent = self.speaking.rows[last]['speaker'] if last >= 0 else None
        active = recent if last >= 0 and time < self.speaking.ends[last] else ''
        level = mouth_level(rms, _SILENCE_RMS)
        frame = self.view(i, active, level, recent)
        state = self.states[i]
        if i+1 < len(self.states) and self.is_host(i) != self.is_host(i+1):
            fade = min(layout.FADE, state['end']-state['start'])
            mix = 1 - (state['end']-time)/fade
            if mix > 0:
                frame = Image.blend(frame, self.view(i+1, active, level, recent), mix)
        cue = self.cues.at(time)
        if cue >= 0:
            box = self.caption_regions.rows[self.caption_regions.at(time)]['box']
            x, y, right, bottom = box
            draw = ImageDraw.Draw(frame, 'RGBA')
            draw.rounded_rectangle(box, layout.CAPTION_RADIUS, fill=layout.CAPTION_FILL)
            text = self.caption_text[cue, box]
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
            index = self.turns.at(time)
            turn = anchor.get('turn', self.turns.rows[index]['number'] if index >= 0 else 0)
            label = f"Shot {state['shot']}  Step {state['step']}  Turn {turn}  Anchor {anchor['time']:.3f}s"
            if time != anchor['time']:
                label += f"  View {time:.3f}s"
            draw.text((x+8,y+tile_h+8), label, fill='white')
        sheet.save(out/'storyboard.png')
