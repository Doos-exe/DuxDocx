"""DuxDocx's text-first PDF -> DOCX converter.

pdfminer.six reads PDF objects and groups glyphs into lines/boxes. This module
reconstructs paragraphs and writes WordprocessingML directly with the standard
library. It does not use a ready-made PDF-to-Word converter or a remote service.
"""

from collections import Counter
from dataclasses import dataclass
from io import BytesIO
import math
import re
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

from pdfminer.converter import PDFPageAggregator
from pdfminer.layout import LAParams, LTChar, LTContainer, LTImage, LTTextBox, LTTextLine
from pdfminer.pdfdocument import PDFDocument, PDFEncryptionError
from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
from pdfminer.pdfpage import PDFPage
from pdfminer.pdfparser import PDFParser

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


@dataclass
class Paragraph:
    runs: list[Run]
    heading: bool = False


@dataclass
class Page:
    width: float
    height: float
    paragraphs: list[Paragraph]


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


def _runs(line: LTTextLine) -> list[Run]:
    runs: list[Run] = []
    for item in line:
        text = _xml_text(item.get_text()).replace("\n", "").replace("\r", "")
        if not text:
            continue
        if isinstance(item, LTChar):
            size = item.size if math.isfinite(item.size) else 11
            size = round(min(72, max(6, size)) * 2) / 2
            font = item.fontname.lower()
            style = (size, any(word in font for word in ("bold", "black", "heavy")),
                     any(word in font for word in ("italic", "oblique")))
        elif runs:
            style = (runs[-1].size, runs[-1].bold, runs[-1].italic)
        else:
            style = (11, False, False)
        if runs and style == (runs[-1].size, runs[-1].bold, runs[-1].italic):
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
        if isinstance(item, (LTTextBox, LTImage)):
            yield item
        elif isinstance(item, LTContainer):
            yield from _blocks(item)


def _paragraphs(box: LTTextBox) -> list[Paragraph]:
    """Join wrapped lines, splitting on indentation, list items, or font changes."""
    paragraphs: list[Paragraph] = []
    previous = None
    previous_size = 11
    for line in box:
        if not isinstance(line, LTTextLine):
            continue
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
            paragraphs.append(Paragraph(runs))
        else:
            last = paragraphs[-1].runs[-1]
            # Keep source hyphens: guessing whether they are discretionary can
            # corrupt names and compound words.
            if not last.text.endswith(("-", "\u2010")):
                last.text += " "
            paragraphs[-1].runs.extend(runs)
        previous, previous_size = line, size
    return paragraphs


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
        image_pages = []
        characters = 0
        unmapped = False
        try:
            for number, source in enumerate(source_pages, 1):
                interpreter.process_page(source)
                layout = device.get_result()
                paragraphs = []
                has_images = False
                for block in _blocks(layout):
                    if isinstance(block, LTImage):
                        has_images = True
                        continue
                    for paragraph in _paragraphs(block):
                        text = "".join(run.text for run in paragraph.runs)
                        characters += len(text)
                        if characters > MAX_CHARACTERS:
                            raise ConversionError("This PDF contains too much text. Split it into smaller files.")
                        unmapped = unmapped or bool(re.search(r"\(cid:\d+\)", text))
                        paragraphs.append(paragraph)
                if has_images:
                    image_pages.append(number)
                if not paragraphs:
                    empty_pages.append(number)
                pages.append(Page(layout.width, layout.height, paragraphs))
        finally:
            device.close()
        if characters == 0:
            raise ConversionError(
                "No selectable text was found. This PDF may be scanned or blank. "
                "Scanned documents need OCR, which this converter does not yet include."
            )
        sizes = Counter()
        for page in pages:
            for paragraph in page.paragraphs:
                for run in paragraph.runs:
                    sizes[run.size] += len(run.text)
        body_size = sizes.most_common(1)[0][0]
        for number, page in enumerate(pages, 1):
            for paragraph in page.paragraphs:
                paragraph.heading = (
                    max(run.size for run in paragraph.runs) >= body_size * 1.25
                    and sum(len(run.text) for run in paragraph.runs) < 180
                )
            if not page.paragraphs:
                page.paragraphs.append(Paragraph([Run(
                    f"[Page {number}: no selectable text; OCR may be needed.]", italic=True,
                )]))
        warnings = [
            "Text conversion only: images, drawings, and table layouts are not reproduced. "
            "Review paragraph order, spacing, and page breaks in Word."
        ]
        if empty_pages:
            warnings.append("No selectable text on page(s) " + ", ".join(map(str, empty_pages))
                            + ". Placeholders were added; scanned pages need OCR.")
        if image_pages:
            warnings.append("Images were omitted on page(s) " + ", ".join(map(str, image_pages)) + ".")
        if unmapped:
            warnings.append("Some font characters could not be decoded. Check the output for (cid:...) markers.")
        return Conversion(_write_docx(pages), len(pages), warnings)
    except ConversionError:
        raise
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


def _section(parent, page: Page):
    section = _word(parent, "sectPr")
    _word(section, "type", val="nextPage")
    width = page.width if math.isfinite(page.width) else 612
    height = page.height if math.isfinite(page.height) else 792
    _word(section, "pgSz", w=round(min(1584, max(144, width)) * 20),
          h=round(min(1584, max(144, height)) * 20))
    _word(section, "pgMar", top=540, right=540, bottom=540, left=540,
          header=0, footer=0, gutter=0)


def _write_docx(pages: list[Page]) -> bytes:
    """Build an OOXML package: editable paragraphs/runs, styles, and sections."""
    document = ET.Element(f"{{{WORD_NS}}}document")
    body = _word(document, "body")
    for index, page in enumerate(pages):
        for paragraph in page.paragraphs:
            node = _word(body, "p")
            properties = _word(node, "pPr")
            if paragraph.heading:
                _word(properties, "pStyle", val="Heading1")
            _word(properties, "spacing", after=120, line=240, lineRule="auto")
            for run in paragraph.runs:
                text_run = _word(node, "r")
                style = _word(text_run, "rPr")
                _word(style, "rFonts", ascii="Calibri", hAnsi="Calibri", cs="Calibri")
                if run.bold:
                    _word(style, "b")
                if run.italic:
                    _word(style, "i")
                _word(style, "sz", val=round(run.size * 2))
                _word(style, "szCs", val=round(run.size * 2))
                # Literal tabs must be Word tab elements, not XML whitespace.
                for part_index, part in enumerate(run.text.split("\t")):
                    if part_index:
                        _word(text_run, "tab")
                    text_node = _word(text_run, "t")
                    text_node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                    text_node.text = part
        if index < len(pages) - 1:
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
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for path, root in (
            ("[Content_Types].xml", types), ("_rels/.rels", root_rels),
            ("word/document.xml", document), ("word/styles.xml", styles),
            ("word/_rels/document.xml.rels", document_rels),
        ):
            archive.writestr(path, ET.tostring(root, encoding="utf-8", xml_declaration=True))
    return output.getvalue()
