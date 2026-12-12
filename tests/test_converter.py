"""Conversion tests use real synthetic PDFs and inspect the resulting OOXML."""

from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import unquote
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from anyio import sleep_forever
from fastapi.testclient import TestClient
from pdfminer.pdfdocument import PDFPasswordIncorrect

from app.conversion import _conversion_lock
from app.converter import ConversionError, DOCX_MEDIA_TYPE, convert_pdf
from app.main import create_app
from app.uploads import MAX_FILE_SIZE
from app.worker_limits import LIMIT_SETUP_FAILED

NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
HEADERS = {"X-DuxDocx-Request": "1"}


def make_document(streams: list[str], *, image: bool = False) -> bytes:
    """Generate PDF pages with standard fonts, real streams, and an xref table."""
    kids = " ".join(f"{6 + 2 * i} 0 R" for i in range(len(streams)))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(streams)} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Oblique /Encoding /WinAnsiEncoding >>",
    ]
    image_id = 6 + 2 * len(streams)
    for i, text in enumerate(streams):
        image_resource = f"/XObject << /Im1 {image_id} 0 R >>" if image else ""
        if image:
            text += "\nq 10 0 0 10 20 20 cm /Im1 Do Q"
        stream = text.encode("cp1252")
        objects.append((
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R /F3 5 0 R >> {image_resource} >> "
            f"/Contents {7 + 2 * i} 0 R >>"
        ).encode())
        objects.append(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream")
    if image:
        objects.append(b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 "
                       b"/ColorSpace /DeviceGray /BitsPerComponent 8 /Length 1 >>\nstream\n\x00\nendstream")
    output = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, obj in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        output.extend(f"{offset:010d} 00000 n \n".encode())
    output.extend(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(output)


SIMPLE_PAGE = "BT /F1 12 Tf 54 700 Td (An editable document.) Tj ET"
FORMATTED_PAGE = (
    "BT /F2 20 Tf 54 730 Td (Project summary) Tj ET\n"
    "BT /F1 12 Tf 54 680 Td (This is the first line of a longer paragraph) Tj "
    "0 -14 Td (which continues here & contains <symbols>.) Tj ET\n"
    "BT /F3 12 Tf 54 620 Td (An italic note with caf\u00e9.) Tj ET"
)


TABLE_TEXT = (
    "BT /F2 12 Tf 60 583 Td (Item) Tj ET\n"
    "BT /F2 12 Tf 166 583 Td (Quantity) Tj ET\n"
    "BT /F1 12 Tf 60 553 Td (Pens & pads) Tj ET\n"
    "BT /F1 12 Tf 166 553 Td (12) Tj ET\n"
    "BT /F3 12 Tf 60 523 Td (Spare) Tj ET\n"
)
TABLE_LINES = "\n".join(
    [f"54 {y} m 290 {y} l S" for y in (510, 540, 570, 600)]
    + [f"{x} 510 m {x} 600 l S" for x in (54, 160, 290)]
)
TABLE_RECTS = "\n".join(
    f"{x} {y} {width} 30 re S" for x, width in ((54, 106), (160, 130)) for y in (510, 540, 570)
)


def document_xml(content):
    with ZipFile(BytesIO(content)) as archive:
        return ET.fromstring(archive.read("word/document.xml"))


def paragraph_texts(document):
    return ["".join(node.itertext()) for node in document.findall(".//w:p", NS)
            if node.findall(".//w:t", NS)]


def merged_schedule_pdf():
    # The top title spans two columns. The subject in the first column spans two rows.
    rules = [f"54 {y} m 375 {y} l S" for y in (450, 480, 540, 570)]
    rules.append("165 510 m 375 510 l S")
    rules.extend([f"{x} 450 m {x} 570 l S" for x in (54, 165, 375)])
    rules.append("270 450 m 270 540 l S")
    labels = [(60,551,"Group"), (244,551,"Week one"), (60,507,"Sciences"),
              (172,521,"Biology"), (276,521,"214"), (172,491,"Physics"), (276,491,"312"),
              (60,461,"Arts"), (172,461,"History"), (276,461,"204")]
    paint = ["0.88 0.92 1 rg 54 540 321 30 re f", "0 g 0 G"] + rules
    paint.extend(f"BT /F1 12 Tf {x} {y} Td ({label}) Tj ET" for x,y,label in labels)
    return make_document(["\n".join(paint)], image=True)


def pictured_table_pdf(merged=False):
    from PIL import Image, ImageDraw, ImageFont
    image = Image.new("RGB", (680, 360), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=26)
    xs, ys = [30, 310, 620], [44, 114, 184, 254]
    for x in xs:
        draw.line((x, ys[1] if merged and x == xs[1] else ys[0], x, ys[-1]), fill="black", width=3)
    for y in ys:
        draw.line((xs[0], y, xs[-1], y), fill="black", width=3)
    header = ["Schedule", ""] if merged else ["Course", "Room"]
    for r, row in enumerate([header, ["History", "204"], ["Biology", ""]]):
        for c, value in enumerate(row):
            draw.text((xs[c]+18, ys[r]+14), value, font=font, fill="black")
    draw.rectangle((20, 290, 80, 340), fill="red")
    pdf = BytesIO()
    image.save(pdf, "PDF", resolution=144, quality=98)
    return pdf.getvalue()


class ConverterTests(unittest.TestCase):
    def test_wrapped_body_lines_use_flowing_paragraphs(self):
        content = ("BT /F1 12 Tf 54 700 Td (The first line of this longer paragraph) Tj ET\n"
                   "BT /F1 12 Tf 54 679 Td (continues on the next line.) Tj ET\n"
                   "BT /F1 12 Tf 54 630 Td (A separate paragraph.) Tj ET")
        doc = document_xml(convert_pdf(make_document([content])).content)
        self.assertEqual(paragraph_texts(doc), ["The first line of this longer paragraph continues on the next line.",
                                               "A separate paragraph."])
        self.assertIsNone(doc.find(".//w:framePr", NS))
        self.assertIsNone(doc.find(".//w:txbxContent", NS))

    def test_reconstructs_paragraphs_styles_and_unicode(self):
        result = convert_pdf(make_document([FORMATTED_PAGE]))
        document = document_xml(result.content)
        self.assertEqual(paragraph_texts(document), [
            "Project summary",
            "This is the first line of a longer paragraph which continues here & contains <symbols>.",
            "An italic note with caf\u00e9.",
        ])
        self.assertIsNotNone(document.find(".//w:rPr/w:b", NS))
        self.assertIsNotNone(document.find(".//w:rPr/w:i", NS))
        self.assertEqual(document.find(".//w:pStyle", NS).get(f"{{{NS['w']}}}val"), "Heading1")
        self.assertEqual(document.find(".//w:sz", NS).get(f"{{{NS['w']}}}val"), "40")

    def test_package_parts_relationships_and_page_boundaries(self):
        result = convert_pdf(make_document([SIMPLE_PAGE, SIMPLE_PAGE.replace("editable", "second")]))
        self.assertEqual(result.pages, 2)
        with ZipFile(BytesIO(result.content)) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(set(archive.namelist()), {
                "[Content_Types].xml", "_rels/.rels", "word/document.xml",
                "word/styles.xml", "word/_rels/document.xml.rels",
            })
            for name in archive.namelist():
                ET.fromstring(archive.read(name))
            root_rels = ET.fromstring(archive.read("_rels/.rels"))
            self.assertEqual(root_rels[0].get("Target"), "word/document.xml")
        document = document_xml(result.content)
        self.assertEqual(len(document.findall(".//w:sectPr", NS)), 2)
        self.assertIsNotNone(document.find("w:body/w:sectPr", NS))
        self.assertEqual(paragraph_texts(document), ["An editable document.", "An second document."])

    def test_blank_pdf_returns_a_clear_error(self):
        with self.assertRaisesRegex(ConversionError, "No selectable text"):
            convert_pdf(make_document([""]))

    def test_mixed_document_keeps_blank_page_and_marks_it_in_warnings(self):
        result = convert_pdf(make_document([SIMPLE_PAGE, ""]))
        document = document_xml(result.content)
        self.assertEqual(len(document.findall(".//w:sectPr", NS)), 2)
        self.assertEqual(paragraph_texts(document), ["An editable document."])
        self.assertTrue(any("page(s) 2" in note for note in result.warnings))

    def test_text_and_image_share_a_page_without_duplicate_printed_text(self):
        from PIL import Image
        result = convert_pdf(make_document(["0 0 1 rg " + SIMPLE_PAGE], image=True))
        document = document_xml(result.content)
        self.assertEqual(document.find(".//w:color", NS).get(f"{{{NS['w']}}}val"), "0000FF")
        self.assertEqual(paragraph_texts(document), ["An editable document."])
        self.assertIsNone(document.find(".//w:framePr", NS))
        self.assertIsNone(document.find(".//w:txbxContent", NS))
        self.assertIsNone(document.find(".//{*}anchor"))
        self.assertEqual(len(document.findall(".//{*}inline")), 1)
        with ZipFile(BytesIO(result.content)) as archive:
            with Image.open(BytesIO(archive.read("word/media/image1.png"))) as image:
                self.assertEqual(image.size, (25, 25))
                self.assertEqual(image.convert("L").getextrema(), (0, 0))

    def test_backdrop_for_light_text_becomes_paragraph_shading(self):
        stream = "0 0 0.5 rg 40 680 190 50 re f\n1 g\n" + SIMPLE_PAGE
        doc = document_xml(convert_pdf(make_document([stream])).content)
        self.assertIsNone(doc.find(".//w:drawing", NS))
        self.assertIn(doc.find(".//w:pPr/w:shd", NS).get(f"{{{NS['w']}}}fill"), {"00007F", "000080"})
        self.assertEqual(doc.find(".//w:color", NS).get(f"{{{NS['w']}}}val"), "FFFFFF")

    def test_white_decoration_creates_no_picture_or_media_part(self):
        result = convert_pdf(make_document([SIMPLE_PAGE + "\n1 g 5 5 600 700 re f"]))
        with ZipFile(BytesIO(result.content)) as archive:
            self.assertFalse(any(name.startswith("word/media/") for name in archive.namelist()))
        self.assertIsNone(document_xml(result.content).find(".//w:drawing", NS))

    def test_page_and_text_limits_reject_instead_of_truncating(self):
        with self.assertRaisesRegex(ConversionError, "50 pages"):
            convert_pdf(make_document([SIMPLE_PAGE] * 51))
        with patch("app.converter.MAX_CHARACTERS", 10), self.assertRaisesRegex(ConversionError, "too much text"):
            convert_pdf(make_document([SIMPLE_PAGE]))

    def test_malformed_and_pageless_pdfs(self):
        with self.assertRaisesRegex(ConversionError, "could not be read"):
            convert_pdf(b"%PDF-1.4\ninvalid\n%%EOF\n")
        with self.assertRaisesRegex(ConversionError, "does not contain any pages"):
            convert_pdf(make_document([]))

    def test_encryption_error_is_explained(self):
        with patch("app.converter.PDFDocument", side_effect=PDFPasswordIncorrect), self.assertRaisesRegex(ConversionError, "Encrypted PDFs"):
            convert_pdf(make_document([SIMPLE_PAGE]))

    def test_bordered_tables_preserve_cells_styles_order_and_page_sections(self):
        title = "BT /F2 18 Tf 54 635 Td (Supplies) Tj ET"
        for borders in (TABLE_LINES, TABLE_RECTS):
            with self.subTest(borders=borders):
                page = "\n".join([title, borders, TABLE_TEXT])
                document = document_xml(convert_pdf(make_document([page, SIMPLE_PAGE])).content)
                table = document.find("w:body/w:tbl", NS)
                self.assertIsNotNone(table)
                self.assertIsNone(document.find(".//{*}blip"))
                rows = [[paragraph_texts(cell) for cell in row.findall("w:tc", NS)]
                        for row in table.findall("w:tr", NS)]
                self.assertEqual(rows, [[["Item"], ["Quantity"]], [["Pens & pads"], ["12"]], [["Spare"], []]])
                widths = [int(col.get(f"{{{NS['w']}}}w")) for col in table.findall("w:tblGrid/w:gridCol", NS)]
                self.assertEqual(widths, [2120, 2600])
                self.assertIsNotNone(table.find(".//w:b", NS))
                self.assertIsNotNone(table.find(".//w:i", NS))
                self.assertIsNone(table.find(".//w:sectPr", NS))
                self.assertIsNotNone(document.find("w:body/w:p/w:pPr/w:sectPr", NS))
                self.assertEqual(paragraph_texts(document), [
                    "Supplies", "Item", "Quantity", "Pens & pads", "12", "Spare", "An editable document.",
                ])

    def test_close_text_on_both_sides_of_divider_stays_in_its_own_cell(self):
        text = (
            "BT /F1 12 Tf 150 583 Td (A) Tj ET\nBT /F1 12 Tf 162 583 Td (B) Tj ET\n"
            "BT /F1 12 Tf 150 553 Td (C) Tj ET\nBT /F1 12 Tf 162 553 Td (D) Tj ET\n"
        )
        document = document_xml(convert_pdf(make_document([TABLE_LINES + "\n" + text])).content)
        cells = document.findall(".//w:tc", NS)
        self.assertEqual([paragraph_texts(cell) for cell in cells], [["A"], ["B"], ["C"], ["D"], [], []])

    def test_borderless_aligned_text_becomes_a_native_table(self):
        document = document_xml(convert_pdf(make_document([TABLE_TEXT])).content)
        rows = document.findall("w:body/w:tbl/w:tr", NS)
        self.assertEqual([["".join(c.itertext()) for c in row.findall("w:tc", NS)] for row in rows],
                         [["Item", "Quantity"], ["Pens & pads", "12"], ["Spare", ""]])

    def test_borderless_right_aligned_numbers_keep_their_rows(self):
        entries = [(55, 700, "Item"), (185, 700, "Total"), (55, 680, "Pens"),
                   (204, 680, "2"), (55, 660, "Paper"), (191, 660, "120")]
        stream = "\n".join(f"BT /F1 12 Tf {x} {y} Td ({v}) Tj ET" for x,y,v in entries)
        doc = document_xml(convert_pdf(make_document([stream])).content)
        rows = doc.findall("w:body/w:tbl/w:tr", NS)
        self.assertEqual([["".join(cell.itertext()) for cell in row.findall("w:tc", NS)] for row in rows],
                         [["Item", "Total"], ["Pens", "2"], ["Paper", "120"]])
        self.assertEqual(rows[1].findall("w:tc", NS)[1].find(".//w:jc", NS).get(f"{{{NS['w']}}}val"), "right")

    def test_over_budget_grids_fall_back_without_losing_text(self):
        with patch("app.table_layout.MAX_CELLS", 4):
            document = document_xml(convert_pdf(make_document([TABLE_LINES + "\n" + TABLE_TEXT])).content)
        self.assertIsNone(document.find(".//w:tbl", NS))
        self.assertCountEqual(paragraph_texts(document), ["Item", "Quantity", "Pens & pads", "12", "Spare"])

    def test_merged_schedule_can_be_edited_and_reopened(self):
        from docx import Document
        result = convert_pdf(merged_schedule_pdf())
        xml = document_xml(result.content)
        self.assertIsNone(xml.find(".//{*}anchor"))
        self.assertIsNone(xml.find(".//w:tbl//w:drawing", NS))
        self.assertIsNotNone(xml.find(".//w:tcPr/w:shd", NS))
        self.assertIsNotNone(xml.find(".//w:gridSpan", NS))
        self.assertIsNotNone(xml.find(".//w:vMerge", NS))
        doc = Document(BytesIO(result.content))
        table, = doc.tables
        self.assertEqual([[cell.text for cell in row.cells] for row in table.rows], [
            ["Group", "Week one", "Week one"], ["Sciences", "Biology", "214"],
            ["Sciences", "Physics", "312"], ["Arts", "History", "204"],
        ])
        table.cell(1, 2).text = "215"
        saved = BytesIO()
        doc.save(saved)
        self.assertEqual(Document(saved).tables[0].cell(1, 2).text, "215")

    def test_uncertain_scan_value_stays_in_its_cell(self):
        from contextlib import contextmanager
        @contextmanager
        def reader():
            values = iter(["Course", "Room", "History", None, "Biology", ""])
            yield lambda image: next(values)

        with patch("app.converter.cell_reader", reader):
            result = convert_pdf(pictured_table_pdf())
        doc = document_xml(result.content)
        rows = doc.findall("w:body/w:tbl/w:tr", NS)
        self.assertEqual(len(rows), 3)
        cells = rows[1].findall("w:tc", NS)
        self.assertEqual("".join(cells[0].itertext()), "History")
        self.assertIsNotNone(cells[1].find(".//{*}inline"))
        self.assertIsNone(doc.find(".//{*}anchor"))
        self.assertTrue(any("kept as pictures" in warning for warning in result.warnings))

    def test_scanned_merged_header_is_one_editable_cell(self):
        result = convert_pdf(pictured_table_pdf(merged=True))
        doc = document_xml(result.content)
        rows = doc.findall("w:body/w:tbl/w:tr", NS)
        self.assertEqual([["".join(c.itertext()) for c in row.findall("w:tc", NS)] for row in rows],
                         [["Schedule"], ["History", "204"], ["Biology", ""]])
        self.assertEqual(rows[0].find(".//w:gridSpan", NS).get(f"{{{NS['w']}}}val"), "2")

    @unittest.skipUnless(sys.platform == "win32" or sys.platform.startswith("linux"), "OS worker memory limit")
    def test_os_enforces_worker_memory_limit(self):
        # Exercise the OS limit in a short-lived process using an ordinary allocation.
        script = (
            "from app.worker_limits import limit_worker_memory\n"
            "limit_worker_memory(96 * 1024 * 1024)\n"
            "try:\n    bytearray(112 * 1024 * 1024)\n"
            "except MemoryError:\n    pass\n"
            "else:\n    raise AssertionError('worker memory limit was not applied')\n"
        )
        subprocess.run([sys.executable, "-B", "-c", script], cwd=Path(__file__).resolve().parents[1],
                       capture_output=True, check=True, timeout=10)

    def test_list_lines_stay_separate(self):
        result = convert_pdf(make_document([
            "BT /F1 12 Tf 54 700 Td (1. First item) Tj 0 -14 Td (2. Second item) Tj ET"
        ]))
        self.assertEqual(paragraph_texts(document_xml(result.content)), ["1. First item", "2. Second item"])


class ConversionAPITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="duxdocx-conversion-tests-")
        cls.addClassCleanup(cls.temp.cleanup)
        cls.storage = Path(cls.temp.name) / "data"
        cls.client = TestClient(create_app(cls.storage), base_url="http://127.0.0.1:8000")
        cls.client.__enter__()
        cls.addClassCleanup(cls.client.__exit__, None, None, None)
        cls.pdf = make_document([FORMATTED_PAGE])

    def upload(self, content=None, filename="report.pdf", headers=None):
        return self.client.post("/api/convert", headers=HEADERS if headers is None else headers,
                                files={"file": (filename, self.pdf if content is None else content, "application/pdf")})

    def test_download_is_editable_docx_without_registry_changes_or_saved_files(self):
        files_before = {str(path) for path in self.storage.rglob("*")}
        records_before = self.client.get("/api/documents").json()
        response = self.upload(make_document([FORMATTED_PAGE + "\n" + TABLE_LINES + "\n" + TABLE_TEXT]))
        self.assertEqual(response.status_code, 200, response.text[:100])
        self.assertEqual(response.headers["content-type"], DOCX_MEDIA_TYPE)
        self.assertIn("attachment;", response.headers["content-disposition"])
        self.assertIn("report.docx", response.headers["content-disposition"])
        self.assertEqual(response.headers["X-DuxDocx-Pages"], "1")
        self.assertTrue(json.loads(response.headers["X-DuxDocx-Warnings"]))
        self.assertEqual(response.headers["cache-control"], "no-store")
        document = document_xml(response.content)
        self.assertIn("Project summary", paragraph_texts(document))
        self.assertEqual(len(document.findall(".//w:tbl/w:tr", NS)), 3)
        self.assertEqual(records_before, self.client.get("/api/documents").json())
        self.assertEqual(files_before, {str(path) for path in self.storage.rglob("*")})

    def test_unicode_filename_is_safe_and_retained(self):
        response = self.upload(filename="../caf\u00e9 notes.PDF")
        self.assertEqual(response.status_code, 200)
        disposition = response.headers["content-disposition"]
        self.assertIn("caf\u00e9 notes.docx", unquote(disposition))
        self.assertNotIn("../", unquote(disposition))

    def test_invalid_unsupported_and_oversized_uploads(self):
        cases = [
            (b"", 400), (b"not a PDF", 415),
            (b"%PDF-1.4\nnot a valid PDF\n%%EOF\n", 422),
            (make_document([""]), 422),
            (b"x" * (MAX_FILE_SIZE + 1), 413),
        ]
        for content, status in cases:
            with self.subTest(status=status):
                response = self.upload(content)
                self.assertEqual(response.status_code, status, response.text[:200])
                self.assertIsInstance(response.json()["detail"], str)
                self.assertNotIn("Traceback", response.text)
        self.assertEqual(self.upload(filename="report.docx").status_code, 415)

    def test_visible_graphics_are_cropped_inline_at_their_source_scale(self):
        from PIL import Image
        pdf = make_document(["1 0 0 rg 72 72 100 100 re f", ""], image=True)
        response = self.client.post("/api/convert", headers=HEADERS,
                                    files={"file": ("scan.pdf", pdf, "application/pdf")})
        self.assertEqual(response.status_code, 200, response.text[:80])
        self.assertEqual(response.headers["X-DuxDocx-Pages"], "2")
        with ZipFile(BytesIO(response.content)) as archive:
            doc = ET.fromstring(archive.read("word/document.xml"))
            self.assertIsNone(doc.find(".//{*}anchor"))
            extents = doc.findall(".//{*}inline/{*}extent")
            self.assertEqual([(int(e.get("cx")), int(e.get("cy"))) for e in extents],
                             [(100*12700, 100*12700), (10*12700, 10*12700), (10*12700, 10*12700)])
            with Image.open(BytesIO(archive.read("word/media/image1.png"))) as image:
                self.assertEqual(image.size, (250, 250))
                self.assertEqual(image.getpixel((125, 125))[:3], (255, 0, 0))

    def test_scanned_table_download_has_editable_cells_and_keeps_other_artwork(self):
        from PIL import Image
        response = self.upload(pictured_table_pdf())
        self.assertEqual(response.status_code, 200, str(response.content[:150]))
        doc = document_xml(response.content)
        rows = doc.findall("w:body/w:tbl/w:tr", NS)
        self.assertEqual([["".join(cell.itertext()) for cell in row.findall("w:tc", NS)] for row in rows],
                         [["Course", "Room"], ["History", "204"], ["Biology", ""]])
        self.assertIsNone(doc.find(".//w:tblpPr", NS))
        with ZipFile(BytesIO(response.content)) as archive:
            with Image.open(BytesIO(archive.read("word/media/image1.png"))) as artwork:
                self.assertLess(artwork.width, 90)
                self.assertLess(artwork.height, 75)
                r, g, b = artwork.getpixel((artwork.width//2, artwork.height//2))
                self.assertGreater(r, 200)
                self.assertLess(max(g, b), 50)

    def test_large_conversion_upload_stays_in_memory(self):
        # Exceed Starlette's usual 1 MiB rollover threshold with a PDF comment.
        content = make_document([SIMPLE_PAGE + "\n%" + " " * (1024 * 1024) + "\n"])
        with patch("tempfile.SpooledTemporaryFile.rollover", side_effect=AssertionError("spilled to disk")):
            response = self.upload(content)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(paragraph_texts(document_xml(response.content)), ["An editable document."])

    def test_stalled_upload_releases_slot_and_reports_timeout(self):
        async def stalled_upload(*args, **kwargs):
            await sleep_forever()

        with patch("app.conversion.UPLOAD_TIMEOUT", 0.01), patch("app.conversion.read_pdf", stalled_upload):
            self.assertEqual(self.upload().status_code, 408)
        self.assertEqual(self.upload().status_code, 200)

    def test_worker_limit_setup_failure_is_reported(self):
        with patch("app.conversion.subprocess.run", return_value=subprocess.CompletedProcess([], LIMIT_SETUP_FAILED)):
            self.assertEqual(self.upload().status_code, 503)

    def test_origin_and_request_header_protection(self):
        self.assertEqual(self.upload(headers={}).status_code, 403)
        self.assertEqual(self.upload(headers={**HEADERS, "Origin": "https://example.com"}).status_code, 403)

    def test_timeout_and_busy_errors_release_the_converter(self):
        with _conversion_lock, patch("app.conversion.read_pdf") as read_pdf:
            self.assertEqual(self.upload().status_code, 429)
            read_pdf.assert_not_called()
        with patch("app.conversion.subprocess.run", side_effect=subprocess.TimeoutExpired("converter", 45)):
            response = self.upload()
            self.assertEqual(response.status_code, 422)
            self.assertIn("too long", response.json()["detail"])
        self.assertEqual(self.upload().status_code, 200)

    def test_pdf_to_word_has_its_own_page(self):
        home = self.client.get("/").text
        self.assertIn('href="/pdf-to-word"', home)
        self.assertIn('id="sign-form"', home)
        self.assertNotIn('id="convert-form"', home)
        self.assertIn('href="/pdf-to-word"', self.client.get("/database").text)
        response = self.client.get("/pdf-to-word")
        self.assertEqual(response.status_code, 200)
        html = response.text
        self.assertIn('href="/pdf-to-word" aria-current="page"', html)
        self.assertNotIn('id="sign-form"', html)
        self.assertNotIn('id="verify-form"', html)
        self.assertIn('id="convert-form"', html)
        self.assertNotIn('id="convert-mode"', html)
        self.assertIn('id="convert-download"', html)
        self.assertNotIn('id="open-guide"', html)


if __name__ == "__main__":
    unittest.main()
