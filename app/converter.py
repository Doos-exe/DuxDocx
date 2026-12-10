"""DuxDocx's text-first PDF -> DOCX converter.

pdfminer.six reads PDF objects and groups glyphs into lines/boxes. This module
reconstructs paragraphs and writes WordprocessingML directly with the standard
library. It does not use a ready-made PDF-to-Word converter or a remote service.
"""

from collections import Counter
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass, field
from functools import lru_cache
from io import BytesIO
from itertools import groupby
import math
import re
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

import pypdfium2 as pdfium
from PIL import Image
from pdfminer.pdftypes import resolve1
from pdfminer.converter import PDFPageAggregator
from pdfminer.layout import LAParams, LTChar, LTContainer, LTImage, LTLine, LTRect, LTTextBox, LTTextLine
from pdfminer.pdfdocument import PDFDocument, PDFEncryptionError
from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
from pdfminer.pdfpage import PDFPage
from pdfminer.pdfparser import PDFParser

from app.appearance import MAX_IMAGE_BYTES, Picture, inline_artwork, inline_drawing, render_artwork
from app.raster_tables import cell_reader, find_pixel_grids, remaining_artwork
from app.table_layout import Grid, aligned_text_grids, find_grids
from app.worker_limits import MEMORY_ERROR

MAX_PAGES = 50
MAX_CHARACTERS = 500_000
DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CONTENT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
ET.register_namespace("w", WORD_NS)


class ConversionError(Exception):
    """A conversion failure safe to show to the user."""


@dataclass
class Run:
    text: str
    size: float = 11
    bold: bool = False
    italic: bool = False
    font: str = "Calibri"
    color: str = "000000"


@dataclass
class Paragraph:
    runs: list[Run]
    heading: bool = False
    left: float = 0
    right: float = 0
    top: float = 0
    bottom: float = 0
    shading: str | None = None


@dataclass(eq=False)
class Table:
    widths: list[int]
    rows: list[list[list[Paragraph | Picture]]]
    left: float
    top: float
    heights: list[int]
    ruled: bool = True
    spans: dict = field(default_factory=dict)
    owners: dict = field(default_factory=dict)
    shading: dict = field(default_factory=dict)

    @property
    def right(self):
        return self.left + sum(self.widths)

    @property
    def bottom(self):
        return self.top - sum(self.heights)

    def paragraphs(self):
        for row in self.rows:
            for cell in row:
                yield from (item for item in cell if isinstance(item, Paragraph))


@dataclass
class Page:
    width: float
    height: float
    blocks: list[Paragraph | Table | Picture]
    unit: float
    left_edge: float
    top_edge: float
    artwork: bytes | None = None

    @property
    def left_margin(self):
        return max(0, min(((block.left - self.left_edge) * self.unit for block in self.blocks), default=0))

    def contains_line(self, line):
        x = ((line.x0 + line.x1) / 2 - self.left_edge) * self.unit
        y = (self.top_edge - (line.y0 + line.y1) / 2) * self.unit
        return 0 <= x <= self.width and 0 <= y <= self.height


@dataclass
class Conversion:
    content: bytes
    pages: int
    warnings: list[str]


def _xml_text(text: str) -> str:
    # XML 1.0 cannot contain most control characters or unpaired surrogates.
    return "".join(
        char for char in text
        if char in "\t\n\r" or 0x20 <= ord(char) <= 0xD7FF
        or 0xE000 <= ord(char) <= 0xFFFD or 0x10000 <= ord(char) <= 0x10FFFF
    )


@lru_cache(maxsize=512)
def _font_family(name):
    name = re.sub(r"^[A-Z]{6}\+", "", _xml_text(name))
    name = re.sub(r"(?:PSMT|MT)$", "", name, flags=re.I)
    name = re.sub(r"[-,](?:BoldItalic|BoldOblique|Regular|Italic|Oblique|Bold|Roman)$", "", name, flags=re.I)
    name = re.sub(r"(?:BoldItalic|BoldOblique|Bold|Italic|Oblique)$", "", name, flags=re.I)
    aliases = {"times": "Times New Roman", "timesnewromanps": "Times New Roman",
               "timesnewroman": "Times New Roman", "couriernewps": "Courier New",
               "arial": "Arial", "couriernew": "Courier New"}
    return aliases.get(name.lower(), name[:63]) or "Calibri"


def _font_color(graphics):
    value = graphics.ncolor
    if isinstance(value, (list, tuple)) and not all(isinstance(v, (int, float)) for v in value):
        return "000000"
    if isinstance(value, (int, float)):
        channels = (value,) * 3
    elif isinstance(value, (list, tuple)) and len(value) == 3:
        channels = value
    elif isinstance(value, (list, tuple)) and len(value) == 4:
        c, m, y, k = value
        channels = [(1 - component) * (1 - k) for component in (c, m, y)]
    else:
        return "000000"
    return "".join(f"{round(max(0, min(1, channel)) * 255):02X}" for channel in channels)


def _runs(line: LTTextLine) -> list[Run]:
    runs: list[Run] = []
    for item in line:
        text = _xml_text(item.get_text()).replace("\n", "").replace("\r", "")
        if not text:
            continue
        if isinstance(item, LTChar):
            size = item.size if math.isfinite(item.size) else 11
            size = round(min(1638, max(1, size)) * 2) / 2
            font = item.fontname.lower()
            style = (size, any(word in font for word in ("bold", "black", "heavy")),
                     any(word in font for word in ("italic", "oblique")), _font_family(item.fontname),
                     _font_color(item.graphicstate))
        elif runs:
            style = (runs[-1].size, runs[-1].bold, runs[-1].italic, runs[-1].font, runs[-1].color)
        else:
            style = (11, False, False, "Calibri", "000000")
        if runs and style == (runs[-1].size, runs[-1].bold, runs[-1].italic, runs[-1].font, runs[-1].color):
            runs[-1].text += text
        else:
            runs.append(Run(text, *style))
    while runs and not runs[0].text.strip():
        runs.pop(0)
    while runs and not runs[-1].text.strip():
        runs.pop()
    if runs:
        runs[0].text = runs[0].text.lstrip()
        runs[-1].text = runs[-1].text.rstrip()
    return runs


def _blocks(container):
    for item in container:
        if isinstance(item, (LTTextBox, LTImage, LTLine, LTRect)):
            yield item
        elif isinstance(item, LTContainer):
            yield from _blocks(item)


def _paragraphs(lines: Iterable[LTTextLine]) -> list[Paragraph]:
    """Join wrapped lines, splitting on indentation, list items, or font changes."""
    paragraphs: list[Paragraph] = []
    previous = None
    previous_size = 11
    for line in lines:
        runs = _runs(line)
        if not runs:
            continue
        size = max(run.size for run in runs)
        text = "".join(run.text for run in runs)
        starts_item = re.match(r"^(?:[\u2022\u25cf\u25e6*-]|\d+[.)])\s", text)
        new_paragraph = (
            previous is None or starts_item or abs(size - previous_size) >= 2
            or abs(line.x0 - previous.x0) > size * 1.2
            or previous.y0 - line.y1 > size * 0.65
        )
        if new_paragraph:
            paragraphs.append(Paragraph(runs, left=line.x0, right=line.x1, top=line.y1, bottom=line.y0))
        else:
            paragraphs[-1].left = min(paragraphs[-1].left, line.x0)
            paragraphs[-1].bottom = min(paragraphs[-1].bottom, line.y0)
            paragraphs[-1].right = max(paragraphs[-1].right, line.x1)
            last = paragraphs[-1].runs[-1]
            # Keep source hyphens: guessing whether they are discretionary can
            # corrupt names and compound words.
            if not last.text.endswith(("-", "\u2010")):
                last.text += " "
            paragraphs[-1].runs.extend(runs)
        previous, previous_size = line, size
    return paragraphs


def _page_content(elements, page, recovered=None):
    boxes = [item for item in elements if isinstance(item, LTTextBox)]
    by_line = dict(recovered or {})
    lines = [line for box in boxes for line in box if isinstance(line, LTTextLine) and page.contains_line(line)]
    for ruled, grids in ((True, find_grids(elements)), (False, aligned_text_grids(lines, elements))):
        for grid in grids:
            located = grid.locate(lines)
            if not located:
                continue
            matched, cells = located
            if not by_line.keys().isdisjoint(matched):
                continue
            widths = [right - left for left, right in zip(grid.xs, grid.xs[1:])]
            rows = []
            for row in range(len(grid.ys) - 1):
                values = []
                for col in range(len(widths)):
                    cell_lines = sorted(cells[row, col], key=lambda line: (-line.y1, line.x0))
                    values.append(_paragraphs(cell_lines))
                rows.append(values)
            heights = [top - bottom for bottom, top in zip(grid.ys, grid.ys[1:])]
            table = Table(widths, rows, grid.xs[0], grid.ys[-1], heights[::-1], ruled, grid.spans, grid.owners)
            by_line.update(dict.fromkeys(matched, table))

    emitted = set()
    for box in boxes:
        lines = (line for line in box if isinstance(line, LTTextLine) and page.contains_line(line))
        for table, group in groupby(lines, key=by_line.get):
            if table is None:
                yield from _paragraphs(group)
            elif table not in emitted:
                yield table
                emitted.add(table)


def _join_wrapped_blocks(blocks):
    # Some PDF producers place each physical line in a separate text box.
    joined = []
    for block in blocks:
        prev = joined[-1] if joined else None
        if isinstance(prev, Paragraph) and isinstance(block, Paragraph):
            size = prev.runs[-1].size
            gap = prev.bottom - block.top
            text = "".join(run.text for run in prev.runs)
            if (0 <= gap <= size * 0.85 and abs(prev.left - block.left) <= size * 0.4
                    and prev.runs[-1].font == block.runs[0].font and size == block.runs[0].size
                    and len(text) >= 25 and not text.endswith((".", "!", "?", ":"))
                    and not re.match(r"^(?:[•*-]|\d+[.)])\s", block.runs[0].text)):
                if not text.endswith(("-", "‐")):
                    prev.runs[-1].text += " "
                prev.runs.extend(block.runs)
                prev.bottom = block.bottom
                prev.right = max(prev.right, block.right)
                continue
        joined.append(block)
    return joined


def _read_picture_tables(page, elements):
    """Replace a pictured grid only after all occupied cells have usable text."""
    recognized = {}
    inserted = []
    skipped = False
    pictures = [element for element in elements if isinstance(element, LTImage)]
    if not pictures:
        return False, False
    with Image.open(BytesIO(page.artwork)) as image, cell_reader() as read:
        sx = page.width / (page.unit * image.width)
        sy = page.height / (page.unit * image.height)
        lines = [line for box in elements if isinstance(box, LTTextBox)
                 for line in box if isinstance(line, LTTextLine) and page.contains_line(line)]
        existing = [block for block in page.blocks if isinstance(block, Table)]
        for pixel_grid in find_pixel_grids(image):
            xs = [page.left_edge + (a+b)/2*sx for a, b in pixel_grid.xs]
            ys = [page.top_edge - (a+b)/2*sy for a, b in pixel_grid.ys]
            if not any(pic.x0 <= xs[0]+2 and pic.x1 >= xs[-1]-2 and
                       pic.y0 <= ys[-1]+2 and pic.y1 >= ys[0]-2 for pic in pictures):
                continue
            if any(t.left < xs[-1] and t.left + sum(t.widths) > xs[0]
                   and t.top > ys[-1] and t.bottom < ys[0] for t in existing):
                continue
            inside = [line for line in lines if line.x1 > xs[0] and line.x0 < xs[-1]
                      and line.y1 > ys[-1] and line.y0 < ys[0]]
            located = Grid(xs, ys[::-1], pixel_grid.owners, pixel_grid.spans).locate(inside) if inside else None
            if inside and not located:
                skipped = True
                continue
            matched, native = located or (set(), {})
            if not recognized.keys().isdisjoint(matched):
                continue
            rows = []
            occupied = set()
            for r in range(len(ys)-1):
                row = []
                for c in range(len(xs)-1):
                    if pixel_grid.owners.get((r,c), (r,c)) != (r,c):
                        row.append([])
                        continue
                    paragraphs = _paragraphs(sorted(native.get((r, c), []), key=lambda line: -line.y1))
                    if not paragraphs:
                        crop = pixel_grid.cell(image, r, c)
                        value = read(crop)
                        if value is None:
                            # Keep uncertain characters visible inside the correct cell.
                            encoded = BytesIO()
                            crop.save(encoded, format="PNG")
                            row.append([Picture(encoded.getvalue(), xs[c], ys[r], crop.width*sx, crop.height*sy)])
                            skipped = True
                            continue
                        paragraphs = [Paragraph([Run(_xml_text(value.replace("\n", " ")))])] if value else []
                    if paragraphs:
                        occupied.add((r, c))
                    row.append(paragraphs)
                if len(row) != len(xs)-1:
                    break
                rows.append(row)
            if (len(rows) != len(ys)-1 or len({r for r,c in occupied}) < 2
                    or len({c for r,c in occupied}) < 2):
                skipped = True
                continue
            table = Table([b-a for a,b in zip(xs, xs[1:])], rows, xs[0], ys[0],
                          [a-b for a,b in zip(ys, ys[1:])], spans=pixel_grid.spans, owners=pixel_grid.owners)
            existing.append(table)
            if matched:
                recognized.update(dict.fromkeys(matched, table))
            else:
                inserted.append(table)
            left, top, right, bottom = pixel_grid.bounds
            image.paste("white", (left, top, min(image.width, right+1), min(image.height, bottom+1)))
        if recognized or inserted:
            page.artwork = remaining_artwork(image)
            if recognized:
                page.blocks = list(_page_content(elements, page, recognized))
            for table in sorted(inserted, key=lambda t: -t.top):
                index = next((i for i,b in enumerate(page.blocks) if b.top < table.top), len(page.blocks))
                page.blocks.insert(index, table)
    return bool(recognized or inserted), skipped


def convert_pdf(content: bytes) -> Conversion:
    """Extract editable text; reject unsupported inputs without a partial file."""
    try:
        document = PDFDocument(PDFParser(BytesIO(content)))
        if document.encryption:
            raise ConversionError("Encrypted PDFs are not supported. Export an unlocked copy first.")
        source_pages = []
        for page in PDFPage.create_pages(document):
            source_pages.append(page)
            if len(source_pages) > MAX_PAGES:
                raise ConversionError(f"Choose a PDF with {MAX_PAGES} pages or fewer.")
        if not source_pages:
            raise ConversionError("This PDF does not contain any pages.")

        resources = PDFResourceManager(caching=False)
        device = PDFPageAggregator(resources, laparams=LAParams(all_texts=True))
        interpreter = PDFPageInterpreter(resources, device)
        pages = []
        empty_pages = []
        image_bytes = 0
        recovered_pages = []
        uncertain_pages = []
        characters = 0
        sizes = Counter()
        unmapped = False
        try:
            with pdfium.PdfDocument(content) as pdf:
                if len(pdf) != len(source_pages):
                    raise ConversionError("The PDF page list could not be read.")
                pdf.init_forms()
                for number, source in enumerate(source_pages, 1):
                    interpreter.process_page(source)
                    layout = device.get_result()
                    elements = list(_blocks(layout))
                    unit = float(resolve1(source.attrs.get("UserUnit", 1)))
                    with closing(pdf[number - 1]) as rendered:
                        width, height = (value * unit for value in rendered.get_size())
                        if not all(math.isfinite(v) and 36 <= v <= 1584 for v in (width, height)):
                            raise ConversionError("This page size is outside the supported Word range of 0.5 to 22 inches.")
                        mx, my, mr, mt = source.mediabox
                        cx, cy, cr, ct = rendered.get_bbox()
                        offsets = {0: (cx - mx, mt - ct), 90: (cy - my, cx - mx),
                                   180: (mr - cr, cy - my), 270: (mt - ct, mr - cr)}
                        left, top = offsets.get(source.rotate, offsets[0])
                        page = Page(width, height, [], unit, left, layout.height - top)
                        page.blocks.extend(_page_content(elements, page))
                        tables = [block for block in page.blocks if isinstance(block, Table)]
                        page.artwork = render_artwork(rendered, width, height, unit, bool(page.blocks), tables, source)
                    if page.artwork:
                        recovered, uncertain = _read_picture_tables(page, elements)
                        if recovered:
                            recovered_pages.append(number)
                        if uncertain:
                            uncertain_pages.append(number)
                    page.blocks = _join_wrapped_blocks(page.blocks)
                    if page.artwork:
                        if len(page.artwork) > MAX_IMAGE_BYTES:
                            raise ConversionError("The page artwork exceeds 24 MiB. Split the PDF into smaller files.")
                        tables = [b for b in page.blocks if isinstance(b, Table)]
                        source_boxes = [(b.x0, b.y1, b.x1, b.y0) for b in elements if isinstance(b, LTImage)]
                        fills = [(b.x0, b.y1, b.x1, b.y0) for b in elements
                                 if isinstance(b, LTRect) and b.fill and not b.stroke and b.width > 2 and b.height > 2]
                        prose = [b for b in page.blocks if isinstance(b, Paragraph)]
                        pictures = inline_artwork(page, tables, source_boxes, fills, prose)
                        page.artwork = None
                        for picture in sorted(pictures, key=lambda pic: (-pic.top, pic.left)):
                            index = next((i for i,b in enumerate(page.blocks) if b.top < picture.top), len(page.blocks))
                            page.blocks.insert(index, picture)
                    has_text = False
                    for block in page.blocks:
                        if isinstance(block, Picture):
                            image_bytes += len(block.data)
                            continue
                        if isinstance(block, Table):
                            image_bytes += sum(len(item.data) for row in block.rows for cell in row
                                               for item in cell if isinstance(item, Picture))
                        for paragraph in block.paragraphs() if isinstance(block, Table) else (block,):
                            has_text = True
                            text = "".join(run.text for run in paragraph.runs)
                            characters += len(text)
                            if characters > MAX_CHARACTERS:
                                raise ConversionError("This PDF contains too much text. Split it into smaller files.")
                            unmapped = unmapped or bool(re.search(r"\(cid:\d+\)", text))
                            for run in paragraph.runs:
                                sizes[run.size] += len(run.text)
                    if image_bytes > MAX_IMAGE_BYTES:
                        raise ConversionError("The page images exceed 24 MiB. Split the PDF into smaller files.")
                    if not has_text:
                        empty_pages.append(number)
                    pages.append(page)
        finally:
            device.close()
        if not characters and not image_bytes:
            raise ConversionError(
                "No selectable text was found. This PDF may be scanned or blank. "
                "Scanned documents need OCR, which this converter does not yet include."
            )
        body_size = sizes.most_common(1)[0][0] if sizes else 11
        for number, page in enumerate(pages, 1):
            for block in page.blocks:
                if isinstance(block, Paragraph):
                    block.heading = (
                        max(run.size for run in block.runs) >= body_size * 1.25
                        and sum(len(run.text) for run in block.runs) < 180
                    )
        warnings = ["Review font substitution, spacing, and complex layouts in Word."]
        if recovered_pages:
            warnings.append("Review the reconstructed table cells on page(s) " + ", ".join(map(str, recovered_pages)) + ".")
        if uncertain_pages:
            warnings.append("Review table content kept as pictures on page(s) " + ", ".join(map(str, uncertain_pages)) + ".")
        if empty_pages:
            warnings.append("No selectable text on page(s) " + ", ".join(map(str, empty_pages))
                            + ". Scanned words remain in the artwork and need OCR to edit.")
        if unmapped:
            warnings.append("Some font characters could not be decoded. Check the output for (cid:...) markers.")
        return Conversion(_write_docx(pages), len(pages), warnings)
    except ConversionError:
        raise
    except MemoryError as exc:
        raise ConversionError(MEMORY_ERROR) from exc
    except PDFEncryptionError as exc:
        raise ConversionError("Encrypted PDFs are not supported. Export an unlocked copy first.") from exc
    except Exception as exc:
        # PDF parsers can report malformed files through several exception types.
        # Never expose parser internals or document content in an HTTP error.
        raise ConversionError("This PDF could not be read. Try exporting it as a new PDF and upload it again.") from exc


def _word(parent, tag: str, **attributes):
    return ET.SubElement(parent, f"{{{WORD_NS}}}{tag}", {
        f"{{{WORD_NS}}}{name}": str(value) for name, value in attributes.items()
    })


def _page_twips(value, fallback):
    points = value if math.isfinite(value) else fallback
    return round(min(1584, max(36, points)) * 20)


def _section(parent, page: Page):
    section = _word(parent, "sectPr")
    _word(section, "type", val="nextPage")
    _word(section, "pgSz", w=_page_twips(page.width, 612), h=_page_twips(page.height, 792))
    top = max(0, (page.top_edge - page.blocks[0].top) * page.unit) if page.blocks else 0
    right_edge = max((b.right for b in page.blocks), default=page.left_edge)
    right = max(0, min(page.left_margin, page.width - (right_edge - page.left_edge) * page.unit))
    _word(section, "pgMar", top=round(top*20), right=round(right*20), bottom=0, left=round(page.left_margin*20),
          header=0, footer=0, gutter=0)


def _write_paragraph(parent, paragraph: Paragraph, after=120, page=None, unit=1, before=0, align=None):
    node = _word(parent, "p")
    properties = _word(node, "pPr")
    if paragraph.heading:
        _word(properties, "pStyle", val="Heading1")
    if paragraph.shading:
        _word(properties, "shd", val="clear", fill=paragraph.shading)
    _word(properties, "spacing", before=before, after=after, line=240, lineRule="auto")
    if page is not None:
        unit = page.unit
        indent = max(0, (paragraph.left-page.left_edge)*unit - page.left_margin)
        if indent > 1:
            _word(properties, "ind", left=round(indent * 20))
    if align:
        _word(properties, "jc", val=align)
    for run in paragraph.runs:
        text_run = _word(node, "r")
        style = _word(text_run, "rPr")
        _word(style, "rFonts", ascii=run.font, hAnsi=run.font, eastAsia=run.font, cs=run.font)
        if run.bold:
            _word(style, "b")
        if run.italic:
            _word(style, "i")
        _word(style, "color", val=run.color)
        half_points = min(3276, max(2, round(run.size * unit * 2)))
        _word(style, "sz", val=half_points)
        _word(style, "szCs", val=half_points)
        # Literal tabs must be Word tab elements, not XML whitespace.
        for part_index, part in enumerate(run.text.split("\t")):
            if part_index:
                _word(text_run, "tab")
            text_node = _word(text_run, "t")
            text_node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            text_node.text = part
    return properties


def _write_picture(parent, picture, page, media, available, before=0, indent=0):
    media.append(picture.data)
    width = min(picture.width * page.unit, available)
    height = picture.height * width / picture.width
    paragraph = _word(parent, "p")
    prop = _word(paragraph, "pPr")
    _word(prop, "spacing", before=before, after=0, line=round(height*20), lineRule="exact")
    if indent > 0:
        _word(prop, "ind", left=round(indent*20))
    drawing = _word(_word(paragraph, "r"), "drawing")
    drawing.append(inline_drawing(len(media), width, height))


def _write_table(body, table: Table, page: Page, media):
    node = _word(body, "tbl")
    properties = _word(node, "tblPr")
    x = max(0, (table.left - page.left_edge) * page.unit)
    scale = min(20 * page.unit, max(1, (page.width - x) * 20) / sum(table.widths))
    widths = [max(1, round(width * scale)) for width in table.widths]
    _word(properties, "tblW", w=sum(widths), type="dxa")
    _word(properties, "tblInd", w=round(max(0, x-page.left_margin) * 20), type="dxa")
    borders = _word(properties, "tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        _word(borders, edge, val="single" if table.ruled else "nil", sz=4, color="auto")
    _word(properties, "tblLayout", type="fixed")
    margins = _word(properties, "tblCellMar")
    for edge in ("top", "left", "bottom", "right"):
        # Source row heights already include the space above and below text.
        _word(margins, edge, w=0 if edge in ("top", "bottom") else 30, type="dxa")
    grid = _word(node, "tblGrid")
    for width in widths:
        _word(grid, "gridCol", w=width)
    x_edges = [table.left]
    y_edges = [table.top]
    for col_width in table.widths:
        x_edges.append(x_edges[-1] + col_width)
    for row_height in table.heights:
        y_edges.append(y_edges[-1] - row_height)
    for r, (height, row) in enumerate(zip(table.heights, table.rows)):
        tr = _word(node, "tr")
        props = _word(tr, "trPr")
        if height * page.unit < page.height * 0.8:
            _word(props, "cantSplit")
        _word(props, "trHeight", val=round(height * page.unit * 20), hRule="atLeast")
        for c, contents in enumerate(row):
            owner = table.owners.get((r,c), (r,c))
            if c != owner[1]:
                continue
            rowspan, colspan = table.spans.get(owner, (1,1))
            cell = _word(tr, "tc")
            tc_props = _word(cell, "tcPr")
            width = sum(widths[c:c+colspan])
            _word(tc_props, "tcW", w=width, type="dxa")
            if colspan > 1:
                _word(tc_props, "gridSpan", val=colspan)
            if rowspan > 1:
                _word(tc_props, "vMerge", val="restart" if r == owner[0] else "continue")
            if owner in table.shading:
                _word(tc_props, "shd", val="clear", fill=table.shading[owner])
            if (len(contents) == 1 and isinstance(contents[0], Paragraph) and contents[0].top
                    and abs((y_edges[r] - contents[0].top) - (contents[0].bottom - y_edges[r+rowspan])) <= 4):
                _word(tc_props, "vAlign", val="center")
            for item in contents:
                if isinstance(item, Picture):
                    _write_picture(cell, item, page, media, max(1, width/20-3))
                else:
                    align = None
                    if item.right > item.left:
                        left_gap = item.left - x_edges[c]
                        right_gap = x_edges[c+colspan] - item.right
                        if min(left_gap, right_gap) >= 4 and abs(left_gap-right_gap) <= 4:
                            align = "center"
                        elif right_gap <= 10 and left_gap > right_gap + 5:
                            align = "right"
                    _write_paragraph(cell, item, after=0, unit=page.unit, align=align)
            if not contents:
                _word(cell, "p")


def _write_docx(pages: list[Page]) -> bytes:
    """Build an OOXML package: editable paragraphs/runs, styles, and sections."""
    document = ET.Element(f"{{{WORD_NS}}}document")
    body = _word(document, "body")
    media = []
    for index, page in enumerate(pages):
        previous = None
        for i, block in enumerate(page.blocks):
            before = max(0, previous.bottom - block.top) if previous else 0
            before = round(before * page.unit * 20)
            if isinstance(block, Table):
                _write_table(body, block, page, media)
            elif isinstance(block, Picture):
                x = max(0, (block.left-page.left_edge)*page.unit)
                _write_picture(body, block, page, media, max(1, page.width-x),
                               before=before, indent=max(0, x-page.left_margin))
            else:
                following = page.blocks[i+1] if i+1 < len(page.blocks) else None
                after = max(0, block.bottom - following.top) if isinstance(following, Table) else 0
                _write_paragraph(body, block, before=before,
                                 after=round(after*page.unit*20), page=page)
            previous = block
        if index < len(pages)-1:
            if isinstance(previous, (Paragraph, Picture)):
                properties = body[-1].find(f"{{{WORD_NS}}}pPr")
            else:
                properties = _word(_word(body, "p"), "pPr")
                _word(properties, "spacing", after=0, before=0, line=20, lineRule="exact")
            _section(properties, page)
        else:
            _section(body, page)

    styles = ET.Element(f"{{{WORD_NS}}}styles")
    normal = _word(styles, "style", type="paragraph", default=1, styleId="Normal")
    _word(normal, "name", val="Normal")
    heading = _word(styles, "style", type="paragraph", styleId="Heading1")
    _word(heading, "name", val="heading 1")
    _word(heading, "basedOn", val="Normal")
    _word(heading, "next", val="Normal")
    heading_properties = _word(heading, "pPr")
    _word(heading_properties, "keepNext")
    _word(heading_properties, "outlineLvl", val=0)

    types = ET.Element("Types", xmlns=CONTENT_NS)
    ET.SubElement(types, "Default", Extension="rels", ContentType="application/vnd.openxmlformats-package.relationships+xml")
    ET.SubElement(types, "Default", Extension="xml", ContentType="application/xml")
    ET.SubElement(types, "Override", PartName="/word/document.xml",
                  ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml")
    ET.SubElement(types, "Override", PartName="/word/styles.xml",
                  ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml")
    root_rels = ET.Element("Relationships", xmlns=REL_NS)
    ET.SubElement(root_rels, "Relationship", Id="rId1",
                  Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument",
                  Target="word/document.xml")
    document_rels = ET.Element("Relationships", xmlns=REL_NS)
    ET.SubElement(document_rels, "Relationship", Id="rId1",
                  Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles",
                  Target="styles.xml")
    if media:
        ET.SubElement(types, "Default", Extension="png", ContentType="image/png")
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for index, data in enumerate(media, 1):
            target = f"media/image{index}.png"
            ET.SubElement(document_rels, "Relationship", Id=f"image{index}",
                          Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image",
                          Target=target)
            archive.writestr("word/" + target, data)
        for path, root in (
            ("[Content_Types].xml", types), ("_rels/.rels", root_rels),
            ("word/document.xml", document), ("word/styles.xml", styles),
            ("word/_rels/document.xml.rels", document_rels),
        ):
            archive.writestr(path, ET.tostring(root, encoding="utf-8", xml_declaration=True))
    return output.getvalue()
