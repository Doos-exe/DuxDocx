"""Conversion tests use real synthetic PDFs and inspect the resulting OOXML."""

from io import BytesIO
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import unquote
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from fastapi.testclient import TestClient
from pdfminer.pdfdocument import PDFPasswordIncorrect

from app.conversion import _conversion_lock
from app.converter import ConversionError, DOCX_MEDIA_TYPE, convert_pdf
from app.main import create_app
from app.uploads import MAX_FILE_SIZE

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


def document_xml(content):
    with ZipFile(BytesIO(content)) as archive:
        return ET.fromstring(archive.read("word/document.xml"))


def paragraph_texts(document):
    return ["".join(node.itertext()) for node in document.findall(".//w:p", NS)
            if node.findall(".//w:t", NS)]


class ConverterTests(unittest.TestCase):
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

    def test_no_text_and_scanned_pages_have_clear_errors(self):
        for image in (False, True):
            with self.subTest(image=image), self.assertRaisesRegex(ConversionError, "No selectable text.*OCR"):
                convert_pdf(make_document([""], image=image))

    def test_mixed_document_includes_placeholder_and_warning(self):
        result = convert_pdf(make_document([SIMPLE_PAGE, ""]))
        self.assertEqual(result.pages, 2)
        self.assertIn("[Page 2: no selectable text; OCR may be needed.]", paragraph_texts(document_xml(result.content)))
        self.assertTrue(any("page(s) 2" in note for note in result.warnings))

    def test_images_are_reported_as_omitted(self):
        result = convert_pdf(make_document([SIMPLE_PAGE], image=True))
        self.assertTrue(any("Images were omitted on page(s) 1" in note for note in result.warnings))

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
        response = self.upload()
        self.assertEqual(response.status_code, 200, response.text[:100])
        self.assertEqual(response.headers["content-type"], DOCX_MEDIA_TYPE)
        self.assertIn("attachment;", response.headers["content-disposition"])
        self.assertIn("report.docx", response.headers["content-disposition"])
        self.assertEqual(response.headers["X-DuxDocx-Pages"], "1")
        self.assertTrue(json.loads(response.headers["X-DuxDocx-Warnings"]))
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIn("Project summary", paragraph_texts(document_xml(response.content)))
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
            (make_document([""], image=True), 422),
            (b"x" * (MAX_FILE_SIZE + 1), 413),
        ]
        for content, status in cases:
            with self.subTest(status=status):
                response = self.upload(content)
                self.assertEqual(response.status_code, status, response.text[:200])
                self.assertIsInstance(response.json()["detail"], str)
                self.assertNotIn("Traceback", response.text)
        self.assertEqual(self.upload(filename="report.docx").status_code, 415)

    def test_origin_and_request_header_protection(self):
        self.assertEqual(self.upload(headers={}).status_code, 403)
        self.assertEqual(self.upload(headers={**HEADERS, "Origin": "https://example.com"}).status_code, 403)

    def test_timeout_and_busy_errors_release_the_converter(self):
        with _conversion_lock:
            self.assertEqual(self.upload().status_code, 429)
        with patch("app.conversion.subprocess.run", side_effect=subprocess.TimeoutExpired("converter", 45)):
            response = self.upload()
            self.assertEqual(response.status_code, 422)
            self.assertIn("too long", response.json()["detail"])
        self.assertEqual(self.upload().status_code, 200)

    def test_docx_navigation_opens_conversion_section(self):
        html = self.client.get("/").text
        self.assertIn('href="#docx" data-nav="docx"', html)
        self.assertIn('id="convert-form"', html)
        self.assertIn('id="convert-download"', html)
        self.assertNotIn('id="open-guide"', html)


if __name__ == "__main__":
    unittest.main()
