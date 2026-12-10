"""Detect complete ruled tables in page artwork and read cells locally."""

from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import re
import sysconfig

from PIL import Image, ImageOps

from app.table_layout import grids_from_edges

# Work at a bounded detection resolution, but recognize text at full resolution.
MAX_CELLS = 256
MIN_RULE = re.compile(b"\\x00{30,}")


def _parallel_rules(mask):
    groups = defaultdict(list)
    data = mask.tobytes()
    width = mask.width
    count = 0
    for y in range(mask.height):
        row = data[y * width:(y + 1) * width]
        for match in MIN_RULE.finditer(row):
            a, b = match.start(), match.end() - 1
            # Antialiasing can move a rule endpoint by a pixel or two.
            key = next(((x, z) for x in range(a - 2, a + 3) for z in range(b - 2, b + 3)
                        if (x, z) in groups), (a, b))
            bands = groups[key]
            if bands and y <= bands[-1][1] + 1:
                bands[-1][1] = y
            else:
                bands.append([y, y])
                count += 1
                if count > 2048:
                    return {}
    return groups


@dataclass
class PixelGrid:
    # Each band includes the full thickness of a ruling, in source image pixels.
    xs: list
    ys: list
    spans: dict
    owners: dict

    @property
    def bounds(self):
        return self.xs[0][0], self.ys[0][0], self.xs[-1][1], self.ys[-1][1]

    def cell(self, image, row, col):
        height, width = self.spans.get((row,col), (1,1))
        return image.crop((self.xs[col][1] + 1, self.ys[row][1] + 1,
                           self.xs[col + width][0], self.ys[row + height][0]))


def find_pixel_grids(image):
    gray = image.convert("L")
    gray.thumbnail((1400, 1400), Image.Resampling.LANCZOS)
    mask = gray.point(lambda p: 0 if p < 165 else 255)
    horizontal = _parallel_rules(mask)
    if not horizontal:
        return
    vertical = _parallel_rules(mask.transpose(Image.Transpose.TRANSPOSE))
    def edges(groups, flip):
        rules, thickness = [], {}
        for (a,b), bands in groups.items():
            for lo, hi in bands:
                center = round((lo+hi)/2)
                thickness[center] = max(thickness.get(center, 0), hi-lo)
                rules.append((center, -b, -a) if flip else (-center, a, b))
        return rules, thickness

    h, yh = edges(horizontal, False)
    v, xw = edges(vertical, True)

    def upscale(axes, thickness, factor, maximum):
        bands = []
        for pos in axes:
            radius = thickness.get(pos, 0) / 2
            bands.append((max(0, int((pos-radius)*factor)-1),
                          min(maximum-1, round((pos+radius+1)*factor))))
        return bands

    for grid in grids_from_edges(h, v, MAX_CELLS):
        xs = upscale(grid.xs, xw, image.width/mask.width, image.width)
        ys = upscale([-y for y in reversed(grid.ys)], yh, image.height/mask.height, image.height)
        if all(b[0]-a[1] >= 4 for bands in (xs,ys) for a,b in zip(bands,bands[1:])):
            yield PixelGrid(xs, ys, grid.spans, grid.owners)


@contextmanager
def cell_reader():
    """Initialize the bundled English model only when a cell contains ink."""
    engine = None

    def read(cell):
        nonlocal engine
        gray = cell.convert("L")
        ink = gray.point(lambda v: 255 if v < 180 else 0)
        box = ink.getbbox()
        if box is None:
            return ""
        if engine is None:
            from tesserocr import PyTessBaseAPI, PSM
            data = Path(sysconfig.get_path("data")) / "share" / "tessdata"
            engine = PyTessBaseAPI(path=str(data), lang="eng", psm=PSM.SINGLE_BLOCK)
        sample = ImageOps.expand(gray.crop(box), border=12, fill=255)
        engine.SetImage(sample)
        text = engine.GetUTF8Text().strip()
        # Keep the original when any occupied cell cannot be read reliably.
        return text if text and engine.MeanTextConf() >= 65 else None

    try:
        yield read
    finally:
        if engine is not None:
            engine.End()


def remaining_artwork(image):
    if all(extrema == (255, 255) for extrema in image.convert("RGB").getextrema()):
        return None
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()
