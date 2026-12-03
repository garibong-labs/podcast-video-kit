"""Measured text-card components. All dimensions are local to the material block."""
from itertools import accumulate

from PIL import Image, ImageDraw

INK, MUTED, ACCENT = '#2b2420', '#8a7a6c', '#b5603a'
SAND, GREEN = '#e4d5c1', '#3f7d5a'
PALE_INK, PALE_CIRCLE = '#d5c7b5', '#e8dccb'
LABELS = {'question': '기출문제 {number}번', 'related': '함께 다루는 문항',
          'number': '{number}번', 'examples': '예:'}
MEASURE = 1060
SECTION_GAP, ROW_GAP, CHIP_GAP = 28, 18, 12
CHIP_X, CHIP_Y, CIRCLE = 16, 8, 48
CELL_X, CELL_Y = 20, 16
MIN_SIZE = 18


class _BlockTooTall(ValueError):
    """A smaller point size may allow the measured rows to stack."""


class TextCard:
    def __init__(self, fitter, height):
        self.fitter = fitter
        self.height = height
        self.reduction = 0

    def text(self, value, size, *, width=MEASURE, lines=1, bold=False, color=INK, center=False):
        # The show supplies one face. A measured one-pixel stroke gives bold
        # emphasis even for a standalone font with no companion bold face.
        stroke = int(bold)
        layout = self.fitter._fit(value, width-2*stroke, self.height-2*stroke,
                                  max(MIN_SIZE, size-self.reduction), MIN_SIZE,
                                  'Card text', lines)
        widths = [layout.font.getbbox(line, anchor='ls')[2] - left for line, left in layout.lines]
        w = max(widths)
        tile = Image.new('RGBA', (w+2*stroke, layout.height+2*stroke))
        draw = ImageDraw.Draw(tile)
        for i, ((line, left), line_width) in enumerate(zip(layout.lines, widths)):
            x = (w-line_width)//2 if center else 0
            draw.text((x-left+stroke, stroke-layout.top+i*layout.step), line, font=layout.font,
                      fill=color, stroke_width=stroke, anchor='ls')
        return tile

    def stack(self, parts, gap=SECTION_GAP, center=False):
        height = sum(p.height for p in parts) + gap*(len(parts)-1)
        if height > self.height:
            raise _BlockTooTall('Text card exceeds the card height')
        tile = Image.new('RGBA', (max(p.width for p in parts), height))
        y = 0
        for p in parts:
            tile.alpha_composite(p, ((tile.width-p.width)//2 if center else 0, y))
            y += p.height + gap
        return tile

    def row(self, parts, gap=CHIP_GAP):
        width = sum(p.width for p in parts) + gap*(len(parts)-1)
        if width > MEASURE:
            raise ValueError('Row exceeds the card width')
        tile = Image.new('RGBA', (width, max(p.height for p in parts)))
        x = 0
        for p in parts:
            tile.alpha_composite(p, (x, (tile.height-p.height)//2))
            x += p.width + gap
        return tile

    def pill(self, value, size=20, color=INK, fill=SAND):
        text = self.text(value, size, width=MEASURE-2*CHIP_X, bold=True, color=color)
        tile = Image.new('RGBA', (text.width+2*CHIP_X, text.height+2*CHIP_Y))
        ImageDraw.Draw(tile).rounded_rectangle((0, 0, tile.width-1, tile.height-1),
                                               tile.height//2, fill=fill)
        tile.alpha_composite(text, (CHIP_X, CHIP_Y))
        return tile

    def chips(self, label, values):
        current = [self.text(label, 22, color=MUTED)]
        width, rows = current[0].width, []
        for value in values:
            chip = self.pill(value)
            if width + CHIP_GAP + chip.width > MEASURE:
                rows.append(self.row(current))
                current, width = [], 0
            width += (CHIP_GAP if current else 0) + chip.width
            current.append(chip)
        return self.stack([*rows, self.row(current)], CHIP_GAP)

    def chapter(self, v, actions):
        return self.stack([self.text(v['label'], 30, bold=True, color=ACCENT),
                           self.text(v['title'], 60, lines=2, bold=True, center=True),
                           Image.new('RGBA', (400, 2), SAND),
                           self.text(v['subtitle'], 34, lines=2, color=MUTED, center=True)], center=True)

    def question(self, v, actions):
        parts = [self.pill(LABELS['question'].format(number=v['number']), 24, 'white', ACCENT),
                 self.text(v['text'], 38, bold=True, lines=4)]
        if actions.get('related'):
            parts.append(self.chips(LABELS['related'], [LABELS['number'].format(number=n)
                                                       for n in actions['related']]))
        return self.stack(parts)

    def definition(self, v, actions):
        parts = [self.text(v['term'], 58, bold=True), self.text(v['text'], 36, lines=3)]
        if actions.get('note'):
            parts.append(self.pill(actions['note'], 24, 'white', GREEN))
        if actions.get('examples'):
            parts.append(self.chips(LABELS['examples'], actions['examples']))
        return self.stack(parts)

    def bullets(self, v, actions):
        if len(v['items'])*(CIRCLE+ROW_GAP) > self.height:
            raise ValueError('Numbered items exceed the card height')
        parts = [self.text(v['title'], 40, bold=True)]
        for i, item in enumerate(v['items'], 1):
            revealed = i <= actions.get('show', 0)
            number = self.text(str(i), 24, width=CIRCLE-8, bold=True,
                               color='white' if revealed else PALE_INK)
            circle = Image.new('RGBA', (CIRCLE, CIRCLE))
            ImageDraw.Draw(circle).ellipse((0, 0, CIRCLE-1, CIRCLE-1),
                                           fill=ACCENT if revealed else PALE_CIRCLE)
            circle.alpha_composite(number, ((CIRCLE-number.width)//2, (CIRCLE-number.height)//2))
            label = self.text(item, 34, width=MEASURE-CIRCLE-ROW_GAP, lines=None,
                              color=INK if revealed else PALE_INK)
            parts.append(self.row([circle, label], ROW_GAP))
        return self.stack(parts, ROW_GAP)

    def table(self, v, actions):
        rows = [v['columns'], *v['rows']]
        n = len(rows[0])
        if 2*CELL_Y*len(rows) >= self.height:
            raise ValueError('Table rows exceed the card height')
        available = MEASURE-2*CELL_X*n
        if not n or available < n:
            raise ValueError('Table needs space for each column')
        # Divide usable text width according to the widest measured cell in
        # each column. Allocate padding separately so narrow columns keep it.
        weights = [1]*n
        minimum = []
        small = self.fitter._font(MIN_SIZE)
        for column in zip(*rows):
            glyphs = set(''.join(column)) - {'\n', '\r'}
            widths = [small.getbbox(char, anchor='ls') for char in glyphs]
            minimum.append(max(right-left for left, _, right, _ in widths)+2)
        if sum(minimum) > available:
            raise ValueError('Table columns exceed the card width at minimum size')
        for i, row in enumerate(rows):
            font = self.fitter._font(max(MIN_SIZE, (30 if i else 28)-self.reduction))
            for j, cell in enumerate(row):
                for line in cell.splitlines():
                    left, _, right, _ = font.getbbox(line)
                    weights[j] = max(weights[j], right-left+2)
        # Reserve enough space for at least one glyph in every column, even
        # when a neighboring column contains a long paragraph.
        remaining = available-sum(minimum)
        total = sum(weights)
        edges = [0] + [2*CELL_X*i + floor + round(remaining*w/total)
                       for i, (floor, w) in enumerate(zip(accumulate(minimum), accumulate(weights)), 1)]
        bands = []
        for i, row in enumerate(rows):
            cells = [self.text(cell, 30 if i else 28, width=edges[j+1]-edges[j]-2*CELL_X,
                               lines=None, bold=i == 0 or j == 0) for j, cell in enumerate(row)]
            height = max(c.height for c in cells) + 2*CELL_Y
            band = Image.new('RGBA', (MEASURE, height), None if i else SAND)
            for x, cell in zip(edges, cells):
                band.alpha_composite(cell, (x+CELL_X, (height-cell.height)//2))
            if i:
                ImageDraw.Draw(band).line((0, height-1, MEASURE-1, height-1), fill=SAND)
            bands.append(band)
        return self.stack(bands, 0)

    def draw(self, layer, card, visual, actions):
        kind = visual['type']
        compose = {'chapter': self.chapter, 'question': self.question, 'definition': self.definition,
                   'bullets': self.bullets, 'table': self.table}[kind]
        # Individual fields fit their measures first. If their combined rows
        # exceed the available height, retry at smaller measured point sizes.
        for reduction in range(60-MIN_SIZE+1):
            self.reduction = reduction
            try:
                block = compose(visual, actions)
                break
            except _BlockTooTall:
                if self.reduction == 60-MIN_SIZE:
                    raise
        center = (card[0]+card[2])//2
        x = center - (block.width if kind == 'chapter' else MEASURE)//2
        layer.paste(block, (x, card[1]), block)
        # Center using the measured block, independent of how a pale glyph's
        # antialiased edge rounds against the paper during a bullet reveal.
        return x, card[1], x+block.width, card[1]+block.height
