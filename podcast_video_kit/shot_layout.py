"""Geometry and measured material drawing for the 720p shot compositor."""
from functools import lru_cache
from math import ceil
from pathlib import Path
import re

from PIL import Image, ImageChops, ImageDraw, ImageFont

from .render import TextFitter, load_font
from .shots import TEXT_CARDS
from .text_cards import ACCENT, INK, MUTED, TextCard
from .snippets import filter_indices, format_values


SIZE = (1280, 720)
CARD = (40, 28, 1240, 528)
RADIUS = 24
PAPER = '#f7f1e6'
HIGHLIGHT, DIFF, SAME = '#ffe08a', '#f6b98a', '#cfe8c8'
CENTRES = ((150, 630), (1130, 630))
DIAMETER, RING, DIM = 250, 8, .70
CAPTION = (290, 586, 990, 700)
HOST_CAPTION = (150, 586, 1130, 700)
CAPTION_SIZE, CAPTION_MIN, CUE_LIMIT = 32, 19, 38
BLUR, BRIGHTNESS, FADE = 18, .45, .25
BOX_W, BOX_H, GAP = 150, 100, 40
CONTENT_LEFT, CONTENT_RIGHT = 82, 1198
CODE_TOP, CODE_BOTTOM, CODE_GUTTER = 82, 466, 48
CODE_SIZE, CODE_MIN = 34, 18
COMPARE_GAP = 44
INPUT_Y, OUTPUT_Y = 162, 338
TRACE_HEADER, NOTE_Y = 92, 482
HEADER_HEIGHT, NOTE_HEIGHT, NOTE_SIZE = 110, 42, 22
CAPTION_PAD_X, CAPTION_PAD_Y, CAPTION_RADIUS = 20, 10, 18
CAPTION_FILL, CAPTION_INK = (22, 19, 17, 220), '#fffaf0'
SHADOW_OFFSET, SHADOW_BLUR, SHADOW_FILL = 9, 9, (0, 0, 0, 155)
GRADIENT_TOP, GRADIENT_BOTTOM = (26, 45, 54), (13, 25, 34)
CODE_TAB, CODE_ROW_GAP, CODE_TEXT_Y = 4, 10, 4
CODE_PAD, HIGHLIGHT_RADIUS, UNDERLINE_WIDTH = 8, 6, 3
TITLE_HEIGHT, TITLE_ADVANCE, CODE_CAPTION_GAP = 42, 52, 40
BOX_RADIUS, BOX_BORDER, BOX_PAD_X, BOX_PAD_Y = 14, 2, 7, 6
BOX_FILL, DROP_INK = '#fffdfa', '#aa5740'
STRIKE_PAD, STRIKE_WIDTH = 10, 4
ARROW_HALF, ARROW_HEAD, ARROW_STROKE = 6, 10, 3
TILE_WIDTH, TILE_HEIGHT, TILE_LABEL_HEIGHT = 384, 216, 34
MONO_FONTS = (
    '/System/Library/Fonts/Menlo.ttc',
    '/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf',
)


def code_typeface(configured, fallback):
    if configured:
        return lambda size: load_font(configured, size)
    # Noto's CJK TTC includes monospace faces. Standalone fonts take priority.
    for directory in (Path('/usr/share/fonts/opentype/noto'), Path('/Library/Fonts'),
                      Path.home() / 'Library/Fonts'):
        for pattern in ('NotoSansMonoCJK*Regular.otf', 'D2Coding*.ttf', 'SarasaMono*Regular.ttf'):
            match = next(directory.glob(pattern), None)
            if match:
                return lambda size: load_font(match, size)
    collection = Path('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc')
    if collection.is_file():
        for index in range(32):
            try:
                family, _ = ImageFont.FreeTypeFont(str(collection), 18, index=index).getname()
            except OSError:
                break
            if 'Mono' in family and 'KR' in family:
                return lambda size: ImageFont.FreeTypeFont(str(collection), size, index=index)
    path = next((Path(p) for p in MONO_FONTS if Path(p).is_file()), fallback)
    return lambda size: load_font(path, size)


def skeleton(lines):
    """Replace the first simple assignment's target at identifier boundaries."""
    result = next((m[1] for line in lines if (m := re.match(r'^\s*([A-Za-z_]\w*)\s*=(?!=)', line))), None)
    return [re.sub(rf'\b{result}\b', '\x00', line) for line in lines] if result else lines


def circle_box(center, radius):
    x, y = center
    return (x-radius, y-radius, x+radius-1, y+radius-1)


@lru_cache(maxsize=1)
def _host_mask():
    mask = Image.new('L', SIZE)
    draw = ImageDraw.Draw(mask)
    for xy in CENTRES:
        draw.ellipse(circle_box(xy, DIAMETER//2 + RING), fill=255)
    return mask


@lru_cache(maxsize=1)
def card_mask():
    mask = Image.new('L', SIZE)
    left, top, right, bottom = CARD
    ImageDraw.Draw(mask).rounded_rectangle((left, top, right-1, bottom-1), RADIUS, fill=255)
    return mask


def occlusion(layer):
    """The material layer contains only drawn content on uniform paper."""
    ink = ImageChops.difference(layer, Image.new('RGB', SIZE, PAPER))
    return Image.composite(ink, Image.new('RGB', SIZE), _host_mask()).getbbox()


def box_centers(count):
    width = count*(BOX_W+GAP)-GAP
    if width > CONTENT_RIGHT-CONTENT_LEFT:
        raise ValueError('Value row is wider than the card')
    first = (SIZE[0]-width)//2 + BOX_W//2
    return [first + i*(BOX_W+GAP) for i in range(count)]


def down_arrow(draw, src, target):
    y = OUTPUT_Y-ARROW_HEAD
    draw.line((src, INPUT_Y+BOX_H+ARROW_HALF, target, y), fill=MUTED, width=ARROW_STROKE)
    draw.polygon([(target, y), (target-ARROW_HALF, y-ARROW_HEAD),
                  (target+ARROW_HALF, y-ARROW_HEAD)], fill=MUTED)


class CaptionFitter(TextFitter):
    def __init__(self, font):
        self._font_path = font
        self._fonts = {}

    def fit_caption(self, text, box):
        x, y, right, bottom = box
        return self._fit(text, right-x-2*CAPTION_PAD_X, bottom-y-2*CAPTION_PAD_Y,
                         CAPTION_SIZE, CAPTION_MIN, 'Caption', 2, preserve_spacing=True)


class Material(CaptionFitter):
    def __init__(self, font, code_font, cfg, outputs):
        super().__init__(font)
        self.snippets = cfg.get('snippets', {})
        self.data = cfg.get('data', {})
        self.outputs = outputs
        self.mono = lru_cache(maxsize=40)(code_typeface(code_font, font))

    def label(self, draw, text, x, y, width, height, size=CODE_SIZE, mono=False):
        for point in range(size, CODE_MIN-1, -1):
            font = self.mono(point) if mono else self._font(point)
            left, top, right, bottom = draw.multiline_textbbox((0, 0), text, font=font)
            if right-left <= width and bottom-top <= height:
                draw.multiline_text((x-(right+left)/2, y-(bottom+top)/2), text, font=font, fill=INK)
                return
        raise ValueError('Label does not fit its allocated area')

    def code(self, draw, visual, actions):
        compare = visual['type'] == 'code_compare'
        names = [visual['left'], visual['right']] if compare else [visual['snippet']]
        panels = [self.snippets[n].expandtabs(CODE_TAB).splitlines() for n in names]
        top, bottom = CODE_TOP, CODE_BOTTOM
        width = CONTENT_RIGHT - CONTENT_LEFT
        if compare:
            width = (width - COMPARE_GAP)//2
        titles = visual.get('titles', [])
        if titles:
            for i, title in enumerate(titles):
                self.label(draw, title, CONTENT_LEFT + i*(width+COMPARE_GAP) + width//2, top, width, TITLE_HEIGHT)
            top += TITLE_ADVANCE
        caption = visual.get('caption') if actions.get('reveal_caption') else None
        if caption:
            caption = "→ " + caption
        for size in range(CODE_SIZE, CODE_MIN-1, -1):
            font = self.mono(size)
            row_h = sum(font.getmetrics()) + CODE_ROW_GAP
            block_end = top + max(map(len, panels))*row_h
            if caption:
                bounds = draw.multiline_textbbox((0, 0), caption, font=font)
                if (bounds[2]-bounds[0] > width-CODE_GUTTER or
                        block_end+CODE_CAPTION_GAP+bounds[3]-bounds[1] > bottom):
                    continue
            if (block_end <= bottom and
                    all(font.getlength(line) <= width-CODE_GUTTER-2*CODE_PAD and
                        font.getbbox(line)[2]-min(0, font.getbbox(line)[0]) <= width-CODE_GUTTER-2*CODE_PAD
                        for lines in panels for line in lines)):
                break
        else:
            raise ValueError('Code exceeds panel width or height at minimum font size')
        if caption:
            draw.multiline_text((CONTENT_LEFT+CODE_GUTTER-bounds[0], block_end+CODE_CAPTION_GAP-bounds[1]),
                                caption, font=font, fill=ACCENT)
        skeletons = [skeleton(lines) for lines in panels] if compare else []
        for p, lines in enumerate(panels):
            x = CONTENT_LEFT + p*(width+COMPARE_GAP)
            for k, line in enumerate(lines):
                y = top + k*row_h
                fill = None
                if compare:
                    other = skeletons[1-p]
                    same = k < len(other) and skeletons[p][k] == other[k]
                    if actions.get('mark_same' if same else 'mark_diff'):
                        fill = SAME if same else DIFF
                elif k+1 in actions.get('highlight', []):
                    fill = HIGHLIGHT
                if fill:
                    right = x + CODE_GUTTER + ceil(font.getlength(line)) + CODE_PAD
                    draw.rounded_rectangle((x+CODE_GUTTER-HIGHLIGHT_RADIUS, y, right, y+row_h-1),
                                           HIGHLIGHT_RADIUS, fill=fill)
                draw.text((x, y+CODE_TEXT_Y), str(k+1), fill=MUTED, font=self.mono(CODE_MIN))
                draw.text((x+CODE_GUTTER, y+CODE_TEXT_Y), line, fill=INK, font=font)
                token = actions.get('token')
                if fill and token and token in line:
                    offset = line.index(token)
                    left = x+CODE_GUTTER + font.getlength(line[:offset])
                    baseline = y + row_h - UNDERLINE_WIDTH
                    draw.line((left, baseline, left+font.getlength(token), baseline), fill=INK, width=UNDERLINE_WIDTH)

    def boxes(self, draw, labels, y, fill, kept=None, *, centers=None, marked=()):
        if centers is None:
            centers = box_centers(len(labels))
        for i, (center, label) in enumerate(zip(centers, labels)):
            x = center - BOX_W//2
            box = (x, y, x+BOX_W-1, y+BOX_H-1)
            color = HIGHLIGHT if i+1 in marked else fill
            if kept is not None and i in kept:
                color = SAME
            draw.rounded_rectangle(box, BOX_RADIUS, fill=color, outline=MUTED, width=BOX_BORDER)
            self.label(draw, label, x+BOX_W//2, y+BOX_H//2, BOX_W-2*BOX_PAD_X, BOX_H-2*BOX_PAD_Y, mono=True)
            if kept is not None and i not in kept:
                draw.line((x+STRIKE_PAD, y+BOX_H-STRIKE_PAD, x+BOX_W-STRIKE_PAD, y+STRIKE_PAD),
                          fill=DROP_INK, width=STRIKE_WIDTH)
        if not labels:
            self.label(draw, '[]', SIZE[0]//2, y+BOX_H//2, BOX_W, BOX_H, mono=True)
        return centers

    def values(self, draw, visual, actions):
        trace = visual['type'] == 'trace'
        name = actions.get('swap_snippet', visual.get('snippet'))
        heading = self.snippets[name] if trace else visual['name']
        self.label(draw, heading, SIZE[0]//2, TRACE_HEADER, CONTENT_RIGHT-CONTENT_LEFT, HEADER_HEIGHT, mono=True)
        value = self.data[visual['input'] if trace else visual['data']]
        input_is_list = isinstance(value, list)
        inputs = value if input_is_list else [value]
        reveal = trace and actions.get('reveal_output')
        outputs, kept = [], None
        if reveal:
            value = self.outputs[name]
            outputs = value if isinstance(value, list) else [value]
            if input_is_list and isinstance(value, list):
                kept = filter_indices(inputs, outputs)
        xs = self.boxes(draw, [repr(v) for v in inputs], INPUT_Y if trace else (INPUT_Y+OUTPUT_Y)//2,
                        BOX_FILL, kept)
        if reveal:
            labels, changed = format_values(outputs, actions.get('display'))
            targets = self.boxes(draw, labels, OUTPUT_Y, SAME)
            if kept is None:
                # Equal arity maps pairwise. Other results express a whole-input transform.
                for i, x in enumerate(targets):
                    src = xs[i] if len(xs) == len(targets) else SIZE[0]//2
                    down_arrow(draw, src, x)
            if changed:
                self.label(draw, actions['display_note'], SIZE[0]//2, NOTE_Y, CONTENT_RIGHT-CONTENT_LEFT, NOTE_HEIGHT, size=NOTE_SIZE)

    def chain(self, draw, visual, actions):
        if 'snippet' in visual:
            self.label(draw, self.snippets[visual['snippet']], SIZE[0]//2, TRACE_HEADER,
                       CONTENT_RIGHT-CONTENT_LEFT, HEADER_HEIGHT, mono=True)
        marks = actions.get('mark', [])
        inputs = []
        if 'input' in visual:
            labels = [repr(v) for v in self.data[visual['input']]]
            inputs = self.boxes(draw, labels, INPUT_Y, BOX_FILL, marked=marks)
        values = self.data[visual['data']]
        show = actions.get('show', 0)
        centers = box_centers(len(values))[:show]
        if centers:
            self.boxes(draw, [repr(v) for v in values[:show]], OUTPUT_Y, BOX_FILL,
                       centers=centers, marked=[show])
            y = OUTPUT_Y + BOX_H//2
            for a, b in zip(centers, centers[1:]):
                left = a + BOX_W//2 + ARROW_HALF
                tip = b - BOX_W//2 - ARROW_HALF
                draw.line((left, y, tip, y), fill=MUTED, width=ARROW_STROKE)
                draw.polygon([(tip, y), (tip-ARROW_HEAD, y-ARROW_HALF),
                              (tip-ARROW_HEAD, y+ARROW_HALF)], fill=MUTED)
            for pos in marks:
                down_arrow(draw, inputs[pos-1], centers[-1])

    def layer(self, state):
        layer = Image.new('RGB', SIZE, PAPER)
        paper = layer.copy()
        draw = ImageDraw.Draw(layer)
        visual, actions = state['visual'], state['actions']
        bounds = None
        if visual['type'] in ('code', 'code_compare'):
            self.code(draw, visual, actions)
        elif visual['type'] in TEXT_CARDS:
            bounds = TextCard(self, CARD[3]-CARD[1]).draw(layer, CARD, visual, actions)
        elif visual['type'] == 'chain':
            self.chain(draw, visual, actions)
            ink = ImageChops.difference(layer, paper).getbbox()
            # Reserve the complete chain row even when every box is hidden.
            top = min(ink[1], OUTPUT_Y) if ink else OUTPUT_Y
            bounds = (0, top, SIZE[0], OUTPUT_Y+BOX_H)
        else:
            self.values(draw, visual, actions)
        if bounds is None:
            bounds = ImageChops.difference(layer, paper).getbbox()
        if bounds:
            left, top, right, bottom = bounds
            height = bottom - top
            if height > CARD[3] - CARD[1]:
                raise ValueError('Material block exceeds the card height')
            y = (CARD[1] + CARD[3] - height) // 2
            centered = paper.copy()
            centered.paste(layer.crop(bounds), (left, y))
            layer = centered
        outside = Image.composite(paper, layer, card_mask())
        if ImageChops.difference(outside, paper).getbbox():
            raise ValueError('Drawn pixels exceed the rounded paper card')
        return layer
