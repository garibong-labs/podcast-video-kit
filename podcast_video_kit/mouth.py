"""Prepare local portrait poses and select them by speech amplitude."""

from dataclasses import dataclass, field
import math

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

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


# Defaults for one show's portraits. A show may override the four FrameFit
# values per voice with mouth_frame_fit.
# Ellipse radii in lip widths on the EXIF-oriented portrait.
FRAME_RADII = (0.95, 0.60)
FRAME_CENTER_Y = 0.10   # Lip widths below the landmark to clear the nose shadow.
FRAME_CORE = 0.85       # Fraction of each radius with full opacity.
RING_SCALE = 1.20
CONTENT_DELTA = 24       # Largest absolute RGB channel difference, in 8-bit units.
CONTENT_GROW = 3 / 84    # Dilation radius in lip widths.
TONE_SIGMA = 1 / 6       # Gaussian standard deviation in lip widths.
MIN_TONE_WEIGHT = 0.01   # Use the global estimate below 1% local Gaussian support.
# Calibration in pose order (tone / residual, 8-bit units):
# A: 5.24/1.74, 2.67/1.77, 0/0, 5.46/2.04. B: 0/0, 4.61/1.64, 7.41/1.66, 7.83/1.54.
# Limits allow 1.79x the largest measured tone and 1.57x the largest residual.
MAX_RING_TONE = 14.0
MAX_RING_RESIDUAL = 3.2


@dataclass(frozen=True)
class RingScores:
    tone: float
    residual: float


@dataclass(frozen=True)
class FrameFit:
    """Compositing ellipse and ring limits for one voice's mouth frames."""
    radii: tuple[float, float] = FRAME_RADII
    center_y: float = FRAME_CENTER_Y
    max_tone: float = MAX_RING_TONE
    max_residual: float = MAX_RING_RESIDUAL

    def describe(self):
        """One line for the inspection sheet, naming any show overrides."""
        text = (f'ellipse {self.radii[0]:g} x {self.radii[1]:g}, centre {self.center_y:+g}'
                f'   |   limits: tone {self.max_tone:g}, residual {self.max_residual:g}')
        default = FrameFit()
        changed = [name for name in ('radii', 'center_y', 'max_tone', 'max_residual')
                   if getattr(self, name) != getattr(default, name)]
        return text + (f'   |   show override: {", ".join(changed)}' if changed else '   |   defaults')


def _number(value, low, high, *, open_low=False):
    # Comparisons reject NaN and infinities, and accept any size of JSON integer without converting it.
    return type(value) in (int, float) and (low < value if open_low else low <= value) and value <= high


def parse_mouth_frame_fit(value):
    """Validate per-voice overrides and return a FrameFit for each named voice."""
    if not isinstance(value, dict) or not value or value.keys() - {'A', 'B'}:
        raise ValueError('mouth_frame_fit must be an object with A and/or B settings')
    result = {}
    for speaker, raw in value.items():
        name = f'mouth_frame_fit.{speaker}'
        if not isinstance(raw, dict) or not raw:
            raise ValueError(f'{name} must set at least one of radii, center_y, max_tone, max_residual')
        if unknown := sorted(raw.keys() - {'radii', 'center_y', 'max_tone', 'max_residual'}):
            raise ValueError(f'{name} has unknown keys: {", ".join(map(repr, unknown))}')
        fields = {}
        if 'radii' in raw:
            radii = raw['radii']
            if not (isinstance(radii, (list, tuple)) and len(radii) == 2
                    and all(_number(r, 0, 3, open_low=True) for r in radii)):
                raise ValueError(f'{name}.radii needs [horizontal, vertical] in lip widths, '
                                 'each greater than 0 and up to 3')
            fields['radii'] = (float(radii[0]), float(radii[1]))
        if 'center_y' in raw:
            if not _number(raw['center_y'], -1, 1):
                raise ValueError(f'{name}.center_y must be between -1 and 1 lip widths')
            fields['center_y'] = float(raw['center_y'])
        for key in ('max_tone', 'max_residual'):
            if key in raw:
                if not _number(raw[key], 0, 255, open_low=True):
                    raise ValueError(f'{name}.{key} must be greater than 0 and up to 255')
                fields[key] = float(raw[key])
        result[speaker] = FrameFit(**fields)
    return result


@dataclass
class MouthFrames:
    # Like Mouth.box, this box is relative to the alpha-trimmed portrait.
    box: tuple[int, int, int, int]
    patches: list[Image.Image]
    scores: list[RingScores]
    fit: FrameFit = FrameFit()
    # Limit problems kept by a non-strict read, so the poses can still be inspected.
    issues: list = field(default_factory=list)

    def pose(self, image, level):
        posed = image.copy()
        posed.paste(self.patches[level], self.box[:2])
        return posed


def _signature(src):
    return src.size, src.mode, src.getexif().get(274, 1)


def _frame_regions(image, point, fit=FrameFit()):  # noqa: B008 - FrameFit is frozen with immutable fields.
    x, y, width = point
    cx, cy, w = x * image.width, y * image.height, width * image.width
    cy += fit.center_y * w
    rx, ry = (factor * w for factor in fit.radii)

    def clipped_box(scale):
        return (max(0, math.floor(cx-rx*scale)), max(0, math.floor(cy-ry*scale)),
                min(image.width, math.ceil(cx+rx*scale)), min(image.height, math.ceil(cy+ry*scale)))

    # Pixel centers in the oriented source image, including transparent margins.
    l, t, r, b = outer = clipped_box(RING_SCALE)
    ys, xs = np.ogrid[t:b, l:r]
    radius = np.sqrt(((xs+.5-cx)/rx)**2 + ((ys+.5-cy)/ry)**2)
    area = radius <= RING_SCALE
    ring = (radius > 1) & area
    if not ring.any():
        raise ValueError('Mouth frame alignment ring falls outside the portrait')
    left, top, right, bottom = patch = clipped_box(1)
    if left >= right or top >= bottom:
        raise ValueError('Mouth frame ellipse falls outside the portrait')
    radius = radius[top-t:bottom-t, left-l:right-l]
    # Smoothstep feathers from the opaque core to zero at the ellipse boundary.
    u = np.clip((1-radius)/(1-FRAME_CORE), 0, 1)
    mask = Image.fromarray(np.rint(255*u*u*(3-2*u)).astype('uint8'))
    if mask.getextrema()[1] < 255:
        # No pixel centre falls inside the opaque core, so every pose would show the original mouth.
        raise ValueError('Mouth frame ellipse is too small for this lip width to composite any pixel fully')
    return outer, area, ring, patch, mask


def _tone_samples(delta, lip_width, visible_area):
    changed = np.max(np.abs(delta), axis=2) >= CONTENT_DELTA
    grow = max(1, round(lip_width * CONTENT_GROW))
    mask = Image.fromarray((changed & visible_area).astype('uint8'))
    grown = np.asarray(mask.filter(ImageFilter.MaxFilter(2 * grow + 1)))
    return visible_area & (grown == 0)


def _gaussian_blur(values, sigma):
    radius = math.ceil(3 * sigma)
    kernel = np.exp(-0.5 * (np.arange(-radius, radius + 1) / sigma) ** 2)
    kernel /= kernel.sum()

    def blur_line(line):
        # Zero padding excludes samples beyond the measured area.
        return np.convolve(line, kernel, mode='full')[radius:radius + line.size]

    return np.apply_along_axis(blur_line, 0, np.apply_along_axis(blur_line, 1, values))


def _tone_match(original, edited, lip_width, area, ring):
    """Match RGB using visible, low-difference neighbours on the oriented crop."""
    if original.tobytes() == edited.tobytes():
        return original.convert('RGB'), RingScores(0.0, 0.0)
    base = np.asarray(original, dtype=float)
    frame = np.asarray(edited, dtype=float)
    delta = frame[:, :, :3] - base[:, :, :3]
    shared_alpha = np.minimum(base[:, :, 3], frame[:, :, 3]) / 255
    samples = _tone_samples(delta, lip_width, area & (shared_alpha > 0))
    weight = samples * shared_alpha
    if samples.any():
        mean = np.average(delta[samples], axis=0, weights=weight[samples])
        weighted = np.dstack((delta * weight[:, :, None], weight))
        blurred = _gaussian_blur(weighted, lip_width * TONE_SIGMA)
        support = blurred[:, :, 3:]
        offset = np.broadcast_to(mean, delta.shape).copy()
        np.divide(blurred[:, :, :3], support, out=offset, where=support >= MIN_TONE_WEIGHT)
    else:
        # With no usable skin, the ring's signed mean distinguishes a uniform
        # cast from texture. The residual still measures all visible ring pixels.
        visible_ring = ring & (shared_alpha > 0)
        mean = (np.average(delta[visible_ring], axis=0, weights=shared_alpha[visible_ring])
                if visible_ring.any() else np.zeros(3))
        offset = np.broadcast_to(mean, delta.shape).copy()

    # Exact source pixels need no correction, even beside low-contrast edits.
    offset[np.all(delta == 0, axis=2)] = 0
    corrected = np.rint(np.clip(frame[:, :, :3] - offset, 0, 255)).astype('uint8')
    tone = np.abs(offset[ring] * shared_alpha[ring, None]).mean()
    base_rgb = base[ring, :3] * (base[ring, 3:] / 255)
    edited_rgb = corrected[ring] * (frame[ring, 3:] / 255)
    residual = max(np.abs(edited_rgb - base_rgb).mean(), np.abs(frame[ring, 3] - base[ring, 3]).mean())
    return Image.fromarray(corrected), RingScores(float(tone), float(residual))


def _read_mouth_frames(paths, signature, image, bounds, point, speaker, fit, strict=True):
    try:
        outer, area, ring, box, mask = _frame_regions(image, point, fit)
        reference = image.crop(outer)
        original = image.crop(box)
        # Transparent pixels stay transparent, so an ellipse or ring that only covers them does nothing.
        if not ((np.asarray(mask) == 255) & (np.asarray(original.getchannel('A')) > 0)).any():
            raise ValueError('Mouth frame ellipse covers no visible portrait pixel fully')
        if not (ring & (np.asarray(reference.getchannel('A')) > 0)).any():
            raise ValueError('Mouth frame alignment ring covers no visible portrait pixel')
    except ValueError as exc:
        raise ValueError(f'mouth_frames.{speaker}: {exc}. Check mouth_motion.{speaker} and any '
                         f'mouth_frame_fit.{speaker}') from exc
    local_box = (box[0]-outer[0], box[1]-outer[1], box[2]-outer[0], box[3]-outer[1])
    patches, scores, issues = [], [], []
    unusable = False
    for index, path in enumerate(paths):
        where = dict(voice=speaker, index=index)
        label = f'mouth_frames.{speaker}[{index}]'
        try:
            with Image.open(path) as src:
                actual = _signature(src)
                if actual != signature:
                    issues.append(problem('mouth_frame_size',
                        f'{label}: size, mode and orientation {actual} must match {signature}', **where))
                    unusable = True
                    continue
                frame = ImageOps.exif_transpose(src).convert('RGBA')
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            issues.append(problem('invalid_image', f'{label}: {exc}', **where))
            unusable = True
            continue
        corrected, score = _tone_match(reference, frame.crop(outer), point[2]*image.width, area, ring)
        for measure, value, limit in (('tone', score.tone, fit.max_tone),
                                      ('residual', score.residual, fit.max_residual)):
            if value > limit:
                issues.append(problem('mouth_frame_misaligned',
                    f'{label}: ring {measure} {value:.3f} exceeds {limit:g}',
                    measure=measure, value=value, limit=limit, **where))
        patch = Image.composite(corrected.crop(local_box), original.convert('RGB'), mask)
        patch.putalpha(original.getchannel('A'))
        patches.append(patch)
        scores.append(score)
    # A frame over a ring limit is still composited. A non-strict caller receives the poses with
    # the problems attached, shows them for inspection and reports the problems itself.
    if issues and (strict or unusable):
        raise Problems(issues)
    l, t, r, b = box
    return MouthFrames((l-bounds[0], t-bounds[1], r-bounds[0], b-bounds[1]), patches, scores, fit, issues)


def read_portrait(path, point=None, speaker=None, frames=None, fit=None, *, strict=True):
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
        mouth = _read_mouth_frames(frames, signature, image, bounds, point, speaker, fit or FrameFit(), strict)
    return image, bounds, mouth


def mouth_level(rms, threshold):
    if not math.isfinite(rms) or rms < threshold:
        return 0
    # Logarithmic gain avoids hitting the widest pose on every syllable.
    return min(POSE_COUNT - 1, 1 + int(math.log2(min(rms, 1.0) / threshold) / 1.5))
