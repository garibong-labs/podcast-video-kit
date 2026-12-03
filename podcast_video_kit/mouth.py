"""Prepare local portrait poses and select them by speech amplitude."""

from dataclasses import dataclass
import math

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps, ImageStat

from .problems import Problems, problem


POSE_COUNT = 4


def parse_mouth_motion(value):
    if not isinstance(value, dict) or not value or value.keys() - {'A', 'B'}:
        raise ValueError('mouth_motion must be an object with A and/or B landmarks')
    result = {}
    for speaker, point in value.items():
        if not (isinstance(point, (list, tuple)) and len(point) == 3
                and all(type(n) in (int, float) and 0 < n < 1 for n in point)):
            raise ValueError(f'mouth_motion.{speaker} needs [x, y, width], each between 0 and 1')
        result[speaker] = tuple(point)
    return result


@dataclass(frozen=True)
class Mouth:
    box: tuple[int, int, int, int]
    center: tuple[float, float]
    width: float

    @classmethod
    def locate(cls, image, bounds, point, speaker):
        x, y, width = point
        cx, cy, w = x * image.width, y * image.height, width * image.width
        left, top = math.floor(cx - .72*w), math.floor(cy - .38*w)
        right, bottom = math.ceil(cx + .72*w), math.ceil(cy + .38*w)
        l, t, r, b = bounds
        if not (w >= 8 and l <= left < right <= r and t <= top < bottom <= b
                and image.getpixel((int(cx), int(cy)))[3] >= 128):
            raise ValueError(f'mouth_motion.{speaker} needs an opaque mouth center and '
                             'a usable lip area inside the portrait')
        return cls((left-l, top-t, right-l, bottom-t), (cx-left, cy-top), w)

    def pose(self, image, level):
        """Stretch the local lip band, feather its edges, and paint a small cavity."""
        patch = image.crop(self.box)
        width, height = patch.size
        cx, cy = self.center
        lip_half = max(1, round(self.width * .06))
        opening = self.width * .035 * level
        stretch = max(1, round(opening))
        inner_start, inner_end = round(cy) - lip_half, round(cy) + lip_half
        stops = (0, inner_start, inner_end, height)
        stretched = (0, inner_start-stretch, inner_end+stretch, height)
        rgb = patch.convert('RGB')
        warped = Image.new('RGBA', patch.size)
        for i in range(3):
            strip = patch.crop((0, stops[i], width, stops[i+1]))
            warped.paste(strip.resize((width, stretched[i+1]-stretched[i]),
                                      Image.Resampling.BILINEAR), (0, stretched[i]))

        def ellipse_mask(rx, ry, scale):
            mask = Image.new('L', (width*scale, height*scale))
            ImageDraw.Draw(mask).ellipse(tuple(round(n*scale) for n in
                                              (cx-rx, cy-ry, cx+rx, cy+ry)), fill=255)
            return mask if scale == 1 else mask.resize(patch.size, Image.Resampling.LANCZOS)

        color = rgb.getpixel((int(cx), int(cy)))
        cavity = Image.new('RGB', patch.size, tuple(round(c * .30) for c in color))
        texture = Image.composite(warped.convert('RGB'), rgb, warped.getchannel('A'))
        # Close views can enlarge a portrait even when its mouth is wide in source pixels.
        texture = Image.composite(cavity, texture, ellipse_mask(self.width*.40, opening*.82, 2))
        mask = ellipse_mask(self.width*.60, self.width*.32, 2 if self.width < 100 else 1)
        # A soft boundary keeps stationary skin and hair unchanged beyond the patch.
        mask = mask.filter(ImageFilter.GaussianBlur(max(.5, self.width*.028)))
        alpha = patch.getchannel('A')
        posed = Image.composite(texture, rgb, ImageChops.multiply(mask, alpha))
        posed.putalpha(alpha)
        result = image.copy()
        result.paste(posed, self.box[:2])
        return result


# Ellipse radii in lip widths on the EXIF-oriented portrait.
FRAME_RADII = (1.6, 1.1)
RING_SCALE = 1.20
MAX_RING_MAE = 8.0  # Alignment error in 8-bit channel units.


@dataclass
class MouthFrames:
    # Like Mouth.box, this box is relative to the alpha-trimmed portrait.
    box: tuple[int, int, int, int]
    patches: list[Image.Image]
    scores: list[float]

    def pose(self, image, level):
        posed = image.copy()
        posed.paste(self.patches[level], self.box[:2])
        return posed


def _signature(src):
    return src.size, src.mode, src.getexif().get(274, 1)


def _frame_regions(image, point):
    x, y, width = point
    cx, cy, w = x * image.width, y * image.height, width * image.width
    rx, ry = (factor * w for factor in FRAME_RADII)

    def clipped_box(scale):
        return (max(0, math.floor(cx-rx*scale)), max(0, math.floor(cy-ry*scale)),
                min(image.width, math.ceil(cx+rx*scale)), min(image.height, math.ceil(cy+ry*scale)))

    # Pixel centers in the oriented source image, including transparent margins.
    l, t, r, b = outer = clipped_box(RING_SCALE)
    ys, xs = np.ogrid[t:b, l:r]
    radius = np.sqrt(((xs+.5-cx)/rx)**2 + ((ys+.5-cy)/ry)**2)
    ring = Image.fromarray((radius > 1) & (radius <= RING_SCALE)).convert('L')
    if not ring.getbbox():
        raise ValueError('Mouth frame alignment ring falls outside the portrait')
    left, top, right, bottom = patch = clipped_box(1)
    radius = radius[top-t:bottom-t, left-l:right-l]
    # The inner 75% is opaque. Smoothstep feathers to zero at the ellipse boundary.
    u = np.clip((1-radius)/.25, 0, 1)
    mask = Image.fromarray(np.rint(255*u*u*(3-2*u)).astype('uint8'))
    return outer, ring, patch, mask


def _read_mouth_frames(paths, signature, image, bounds, point, speaker):
    outer, ring, box, mask = _frame_regions(image, point)
    reference = image.crop(outer).convert('RGBa')
    original = image.crop(box)
    patches, scores, issues = [], [], []
    for index, path in enumerate(paths):
        where = dict(voice=speaker, index=index)
        label = f'mouth_frames.{speaker}[{index}]'
        try:
            with Image.open(path) as src:
                actual = _signature(src)
                if actual != signature:
                    issues.append(problem('mouth_frame_size',
                        f'{label}: size, mode and orientation {actual} must match {signature}', **where))
                    continue
                frame = ImageOps.exif_transpose(src).convert('RGBA')
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            issues.append(problem('invalid_image', f'{label}: {exc}', **where))
            continue
        delta = ImageChops.difference(reference, frame.crop(outer).convert('RGBa'))
        red, green, blue, alpha = ImageStat.Stat(delta, ring).mean
        score = max((red + green + blue) / 3, alpha)
        if score > MAX_RING_MAE:
            issues.append(problem('mouth_frame_misaligned',
                f'{label}: ring MAE {score:.3f} exceeds {MAX_RING_MAE:g}', value=score, **where))
            continue
        patch = Image.composite(frame.crop(box), original, mask)
        patch.putalpha(original.getchannel('A'))
        patches.append(patch)
        scores.append(score)
    if issues:
        raise Problems(issues)
    l, t, r, b = box
    return MouthFrames((l-bounds[0], t-bounds[1], r-bounds[0], b-bounds[1]), patches, scores)


def read_portrait(path, point=None, speaker=None, frames=None):
    try:
        with Image.open(path) as src:
            signature = _signature(src)
            image = ImageOps.exif_transpose(src).convert('RGBA')
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ValueError(f'Cannot decode portrait {path}: {exc}') from exc
    bounds = image.getbbox()
    if bounds is None:
        raise ValueError(f'Cannot use portrait {path}: portrait is fully transparent')
    mouth = Mouth.locate(image, bounds, point, speaker) if point is not None else None
    if frames is not None:
        if mouth is None:
            raise ValueError(f'mouth_frames.{speaker} requires mouth_motion.{speaker}')
        mouth = _read_mouth_frames(frames, signature, image, bounds, point, speaker)
    return image, bounds, mouth


def mouth_level(rms, threshold):
    if not math.isfinite(rms) or rms < threshold:
        return 0
    # Logarithmic gain avoids hitting the widest pose on every syllable.
    return min(POSE_COUNT - 1, 1 + int(math.log2(min(rms, 1.0) / threshold) / 1.5))
