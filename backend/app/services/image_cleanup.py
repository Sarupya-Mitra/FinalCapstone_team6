"""
Image clean-up before OCR (numpy, no extra dependencies).

    deskew()        straighten photos/scans taken at a slight angle
    remove_lines()  erase table borders: Tesseract reads bordered tables
                    cell by cell and loses quantities and whole rows

Measured on sample_data/scans (table rows read with item, quantity, unit
price and line total on one line):
    plain Tesseract (any page mode)   0/7
    + line removal                    4/7
    + deskew, then line removal       6/7   (the miss is the fax-quality copy)
Ink is found by local contrast, not a fixed threshold, so shading and
the grey wedges of a rotated photo are not mistaken for text.
"""
import numpy as np
from PIL import Image, ImageFilter

DARK = 128
MAX_SKEW_DEGREES = 5.0


def ink_mask(image: Image.Image, contrast: int = 30) -> np.ndarray:
    """
    Pixels clearly darker than their surroundings: text strokes and table
    lines. Comparing with a heavily blurred copy (the local background)
    ignores uneven lighting, shadows and flat fill areas of photos, which a
    fixed threshold would count as ink.
    """
    gray = image.convert("L")
    radius = max(gray.width, gray.height) // 60 or 1
    background = np.asarray(gray.filter(ImageFilter.BoxBlur(radius)), dtype=np.int16)
    return np.asarray(gray, dtype=np.int16) < background - contrast


def skew_angle(image: Image.Image) -> float:
    """
    Angle (degrees) that makes text rows most horizontal: rotate a small
    copy and maximise the variance of the row sums (sharp rows of ink and
    clean gaps between them). Coarse 0.5 deg search, then 0.1 deg refine.
    """
    small = image.convert("L")
    small.thumbnail((900, 900))
    ink = Image.fromarray((ink_mask(small) * 255).astype(np.uint8))

    def score(angle: float) -> float:
        rotated = ink.rotate(angle, resample=Image.NEAREST, expand=False, fillcolor=0)
        rows = (np.asarray(rotated) > 0).sum(axis=1).astype(np.float64)
        return float(np.var(rows))

    coarse = max(np.arange(-MAX_SKEW_DEGREES, MAX_SKEW_DEGREES + 0.01, 0.5), key=score)
    fine = max(np.arange(coarse - 0.5, coarse + 0.51, 0.1), key=score)
    return round(float(fine), 2)


def deskew(image: Image.Image, min_angle: float = 0.2) -> tuple[Image.Image, float]:
    angle = skew_angle(image)
    if abs(angle) < min_angle:
        return image, 0.0
    straight = image.convert("L").rotate(angle, resample=Image.BICUBIC, expand=True, fillcolor=255)
    return straight, angle


def _long_runs(mask: np.ndarray, length: int) -> np.ndarray:
    """Pixels that belong to a run of >= `length` True values along axis 1."""
    width = mask.shape[1]
    if length < 2 or width < length:
        return np.zeros_like(mask)
    # full[:, i]: the window mask[:, i:i+length] is entirely dark
    cs = np.cumsum(np.pad(mask.astype(np.int32), ((0, 0), (1, 0))), axis=1)
    full = (cs[:, length:] - cs[:, :-length]) == length                 # (H, W-length+1)
    # pixel j is covered if some full window starts in [j-length+1, j]
    starts = np.pad(full.astype(np.int32), ((0, 0), (0, length - 1)))   # (H, W)
    cf = np.cumsum(np.pad(starts, ((0, 0), (1, 0))), axis=1)            # (H, W+1)
    j = np.arange(width)
    return (cf[:, j + 1] - cf[:, np.clip(j - length + 1, 0, None)]) > 0


def remove_lines(image: Image.Image) -> Image.Image:
    """Erase long horizontal and vertical dark lines (table borders)."""
    gray = np.asarray(image.convert("L")).copy()
    dark = ink_mask(image)
    height, width = dark.shape
    horizontal = _long_runs(dark, max(width // 6, 2))
    vertical = _long_runs(dark.T, max(height // 25, 2)).T
    gray[horizontal | vertical] = 255
    return Image.fromarray(gray)
