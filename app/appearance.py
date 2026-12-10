"""Render page artwork locally, keeping editable text out of the picture."""

from contextlib import closing
from dataclasses import dataclass
from ctypes import c_float, c_int
from io import BytesIO
from itertools import accumulate
import math
from xml.etree import ElementTree as ET

import pypdfium2 as pdfium
from PIL import Image, ImageChops
from docx.oxml.shape import CT_Inline
from docx.shared import Pt
from lxml import etree


MAX_IMAGE_BYTES = 24 * 1024 * 1024


def _table_border(obj, grids, source):
    """Recognize straight rules and cell outlines already drawn by a Word table."""
    raw = pdfium.raw
    count = raw.FPDFPath_CountSegments(obj)
    if count not in (2, 4, 5):
        return False
    matrices = []
    parent = obj
    while parent:
        matrices.append(parent.get_matrix())
        parent = parent.container
    left, bottom, right, top = source.mediabox
    points = []
    for index in range(count):
        segment = raw.FPDFPath_GetPathSegment(obj, index)
        expected = raw.FPDF_SEGMENT_LINETO if index else raw.FPDF_SEGMENT_MOVETO
        if not segment or raw.FPDFPathSegment_GetType(segment) != expected:
            return False
        x, y = c_float(), c_float()
        if not raw.FPDFPathSegment_GetPoint(segment, x, y):
            return False
        x, y = x.value, y.value
        for matrix in matrices:
            x, y = matrix.on_point(x, y)
        point = {0: (x-left, y-bottom), 90: (y-bottom, right-x),
                 180: (right-x, top-y), 270: (top-y, x-left)}[source.rotate % 360]
        points.append(point)
    if any(abs(ax-bx) > 0.1 and abs(ay-by) > 0.1
           for (ax, ay), (bx, by) in zip(points, points[1:])):
        return False
    xs, ys = zip(*points)
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    fill, stroke = c_int(), c_int()
    if not raw.FPDFPath_GetDrawMode(obj, fill, stroke):
        return False
    for cols, rows in grids:
        if x0 < cols[0]-1 or x1 > cols[-1]+1 or y0 < rows[-1]-1 or y1 > rows[0]+1:
            continue
        if y1-y0 <= 2 and any(abs((y0+y1)/2 - y) <= 1 for y in rows):
            return True
        if x1-x0 <= 2 and any(abs((x0+x1)/2 - x) <= 1 for x in cols):
            return True
        if stroke.value and not fill.value and all(
            any(abs(x-col) <= 1 for col in cols) and any(abs(y-row) <= 1 for row in rows)
            for x, y in points
        ):
            return True
    return False


def render_artwork(page, width, height, unit, has_text, tables, source):
    raw = pdfium.raw
    grids = [(list(accumulate(table.widths, initial=table.left)),
              list(accumulate((-height for height in table.heights), initial=table.top))) for table in tables if table.ruled]
    has_graphics = raw.FPDFPage_GetAnnotCount(page) > 0
    for obj in page.get_objects(max_depth=64):
        replaced = obj.type == raw.FPDF_PAGEOBJ_TEXT and has_text
        if obj.type == raw.FPDF_PAGEOBJ_PATH and grids:
            replaced = _table_border(obj, grids, source)
        if replaced:
            if not raw.FPDFPageObj_SetIsActive(obj, False):
                raise ValueError("Could not separate text from page artwork")
        elif obj.type != raw.FPDF_PAGEOBJ_FORM:
            has_graphics = True
    if not has_graphics:
        return None
    scale = min(2.5, math.sqrt(8_000_000 / (width * height))) * unit
    with closing(page.render(scale=scale, draw_annots=True, limit_image_cache=True)) as bitmap:
        with bitmap.to_pil() as pixels:
            image = BytesIO()
            pixels.save(image, format="PNG")
            return image.getvalue()


@dataclass
class Picture:
    data: bytes
    left: float
    top: float
    width: float
    height: float

    @property
    def right(self):
        return self.left + self.width

    @property
    def bottom(self):
        return self.top - self.height


def _ink_mask(image, background):
    delta = ImageChops.difference(image, Image.new("RGB", image.size, background))
    red, green, blue = delta.split()
    return ImageChops.lighter(ImageChops.lighter(red, green), blue).point(lambda n: 255 if n > 6 else 0)


def _bands(projection, gap):
    runs = []
    for i, value in enumerate(projection):
        if value:
            if runs and i - runs[-1][1] <= gap:
                runs[-1][1] = i + 1
            else:
                runs.append([i, i + 1])
    return runs


def inline_artwork(page, tables, source_boxes, fills, prose):
    """Crop visible artwork and remove table paint already represented by Word."""
    with Image.open(BytesIO(page.artwork)) as opened:
        image = opened.convert("RGB")
    sx = page.width / (page.unit * image.width)
    sy = page.height / (page.unit * image.height)

    def picture(rect):
        x, y, right, bottom = rect
        stream = BytesIO()
        image.crop(rect).save(stream, "PNG")
        return Picture(stream.getvalue(), page.left_edge+x*sx, page.top_edge-y*sy,
                       (right-x)*sx, (bottom-y)*sy)

    def pixels(left, top, right, bottom):
        return (max(0, round((left-page.left_edge)/sx)), max(0, round((page.top_edge-top)/sy)),
                min(image.width, round((right-page.left_edge)/sx)), min(image.height, round((page.top_edge-bottom)/sy)))

    def visible(rect, background="white"):
        x, y, r, b = rect
        if r <= x or b <= y:
            return None
        bounds = _ink_mask(image.crop(rect), background).getbbox()
        return (x+bounds[0], y+bounds[1], x+bounds[2], y+bounds[3]) if bounds else None

    for table in tables:
        xs = list(accumulate(table.widths, initial=table.left))
        ys = list(accumulate((-h for h in table.heights), initial=table.top))
        for r, row in enumerate(table.rows):
            for c, cell in enumerate(row):
                if table.owners.get((r,c), (r,c)) != (r,c):
                    continue
                height, width = table.spans.get((r,c), (1,1))
                x, y, right, bottom = pixels(xs[c], ys[r], xs[c+width], ys[r+height])
                # Sample inside the borders. Solid cell fills are Word shading.
                rect = (x+2, y+2, right-2, bottom-2)
                if rect[0] >= rect[2] or rect[1] >= rect[3]:
                    continue
                corners = [image.getpixel((a,b)) for a in (rect[0],rect[2]-1) for b in (rect[1],rect[3]-1)]
                shade = max(corners, key=corners.count)
                if corners.count(shade) < 3:
                    shade = (255,255,255)
                if min(shade) < 249:
                    table.shading[r,c] = "%02X%02X%02X" % shade
                box = visible(rect, shade)
                if box:
                    cell.append(picture(box))
        x, y, right, bottom = pixels(xs[0], ys[0], xs[-1], ys[-1])
        if right > x and bottom > y:
            image.paste("white", (max(0,x-2), max(0,y-2), min(image.width,right+2), min(image.height,bottom+2)))

    # A solid banner behind lettering belongs to the Word paragraph. Keeping
    # it as a separate inline picture would put the lettering on the next line.
    for left, top, right, bottom in fills:
        paragraphs = [p for p in prose if left-1 <= p.left and p.right <= right+1
                      and bottom-1 <= p.bottom and p.top <= top+1]
        if not paragraphs:
            continue
        x, y, r, b = pixels(left, top, right, bottom)
        if r-x < 5 or b-y < 5:
            continue
        interior = image.crop((x+2, y+2, r-2, b-2))
        if any(high-low > 6 for low, high in interior.getextrema()):
            continue
        color = interior.getpixel((interior.width//2, interior.height//2))
        if min(color) < 249:
            for paragraph in paragraphs:
                paragraph.shading = "%02X%02X%02X" % color
        image.paste("white", (x, y, r, b))

    pictures = []
    # Preserve each embedded photo as one object, including interior whitespace.
    for rect in source_boxes:
        box = visible(pixels(*rect))
        if box:
            pictures.append(picture(box))
            image.paste("white", box)
    mask = _ink_mask(image, "white")
    bounds = mask.getbbox()
    if bounds:
        _, projection = mask.getprojection()
        bands = _bands(projection, max(5, round(10/(sy*page.unit))))
        # Bound the number of separate decorations on illustrated pages.
        if len(bands) > 32:
            bands = [(bounds[1], bounds[3])]
        for y, bottom in bands:
            box = visible((bounds[0], y, bounds[2], bottom))
            if box:
                pictures.append(picture(box))
    return pictures


def inline_drawing(index, width, height):
    inline = CT_Inline.new_pic_inline(index, f"image{index}", f"Picture {index}.png", Pt(width), Pt(height))
    return ET.fromstring(etree.tostring(inline))
