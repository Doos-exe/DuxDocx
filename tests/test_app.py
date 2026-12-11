"""Integration tests use synthetic PDFs and disposable local keys/databases."""

import base64
import hashlib
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from unittest.mock import patch
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient

from app.main import create_app
from app.uploads import MAX_FILE_SIZE, MAX_REQUEST_SIZE

HEADERS = {"X-DuxDocx-Request": "1"}
BASE_URL = "http://127.0.0.1:8000"


def make_pdf(text: str = "Original document") -> bytes:
    """Build a tiny synthetic PDF, including a correct cross-reference table."""
    stream = ("BT /F1 12 Tf 20 100 Td (" + text + ") Tj ET").encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    output = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{number} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref_offset = len(output)
    output.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for offset in offsets:
        output.extend(f"{offset:010d} 00000 n \n".encode())
    output.extend(
        b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n"
        + str(xref_offset).encode() + b"\n%%EOF\n"
    )
    return bytes(output)


def sized_pdf(size: int) -> bytes:
    pdf = make_pdf()
    return pdf[:-6] + b" " * (size - len(pdf)) + pdf[-6:]


class DuxDocxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="duxdocx-tests-")
        self.addCleanup(self.temp.cleanup)
        self.data = Path(self.temp.name) / "data"
        self.client = self.enterContext(
            TestClient(create_app(self.data), base_url=BASE_URL)
        )
        self.pdf = make_pdf()

    def upload(self, endpoint, content=None, filename="document.pdf", content_type="application/pdf"):
        return self.client.post(
            endpoint,
            files={"file": (filename, self.pdf if content is None else content, content_type)},
            headers=HEADERS,
        )

    def test_sign_and_verify_with_independent_signature_check(self):
        response = self.upload("/api/sign")
        self.assertEqual(response.status_code, 201, response.text)
        record = response.json()["document"]
        self.assertEqual(set(record), {"sha256", "filename", "created_at", "size_bytes"})
        self.assertEqual(self.client.get("/api/documents").json()["documents"], [record])
        digest = hashlib.sha256(self.pdf).hexdigest()
        self.assertEqual(record["sha256"], digest)
        self.assertEqual(record["size_bytes"], len(self.pdf))
        self.assertIsNotNone(datetime.fromisoformat(record["created_at"]).tzinfo)

        with closing(sqlite3.connect(self.data / "registry.sqlite3")) as connection, connection:
            signature = connection.execute(
                "SELECT signature FROM documents WHERE sha256 = ?", (digest,)
            ).fetchone()[0]
        public_key = serialization.load_pem_public_key(
            (self.data / "keys" / "public_key.pem").read_bytes()
        )
        # Verify against ORIGINAL bytes rather than our verification helper.
        # This catches an accidental double hash in signing.
        public_key.verify(
            base64.b64decode(signature), self.pdf,
            padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=32),
            hashes.SHA256(),
        )
        result = self.upload("/api/verify").json()
        self.assertTrue(result["verified"])
        self.assertEqual(result["document"], record)
        self.assertEqual(result["message"], "Verified")
        self.assertTrue(result["hash_matches"])
        self.assertTrue(result["signature_valid"])

    def test_delete_record_preserves_other_documents_and_changes_verification(self):
        record = self.upload("/api/sign").json()["document"]
        other_pdf = make_pdf("Another document")
        self.upload("/api/sign", other_pdf)
        url = "/api/documents/" + record["sha256"]
        self.assertEqual(self.client.delete(url).status_code, 403)
        self.assertEqual(self.client.delete(url, headers={**HEADERS, "Origin": "https://example.com"}).status_code, 403)
        self.assertTrue(self.upload("/api/verify").json()["verified"])
        self.assertEqual(self.client.delete(url, headers=HEADERS).status_code, 200)
        self.assertFalse(self.upload("/api/verify").json()["verified"])
        self.assertTrue(self.upload("/api/verify", other_pdf).json()["verified"])
        self.assertEqual(len(self.client.get("/api/documents").json()["documents"]), 1)
        self.assertEqual(self.client.delete(url, headers=HEADERS).status_code, 404)
        self.assertEqual(self.client.delete("/api/documents/invalid", headers=HEADERS).status_code, 400)
        self.assertEqual(self.upload("/api/sign").status_code, 201)

    def test_database_page_and_all_records(self):
        response = self.client.get("/database")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Local Registry", response.text)
        self.assertEqual(self.client.get("/static/database.js").status_code, 200)
        for number in range(55):
            self.upload("/api/sign", make_pdf(f"Record {number}"))
        self.assertEqual(len(self.client.get("/api/documents").json()["documents"]), 55)

    def test_modified_and_unknown_files_fail(self):
        self.upload("/api/sign")
        for content in [make_pdf("Modified document"), make_pdf("Never signed")]:
            with self.subTest(content=content[-20:]):
                response = self.upload("/api/verify", content)
                self.assertEqual(response.status_code, 200)
                result = response.json()
                self.assertFalse(result["verified"])
                self.assertFalse(result["hash_matches"])
                self.assertIsNone(result["signature_valid"])
                self.assertEqual(result["message"], "Verification failed.")

    def test_renamed_duplicate_keeps_original_record(self):
        first = self.upload("/api/sign").json()["document"]
        second = self.upload("/api/sign", filename="renamed.PDF")
        self.assertEqual(second.status_code, 200)
        self.assertTrue(second.json()["already_registered"])
        self.assertEqual(second.json()["document"], first)
        self.assertTrue(self.upload("/api/verify", filename="renamed.pdf").json()["verified"])
        self.assertEqual(len(self.client.get("/api/documents").json()["documents"]), 1)

    def test_different_documents_with_same_name_have_separate_records(self):
        self.upload("/api/sign")
        self.assertEqual(self.upload("/api/sign", make_pdf("Second")).status_code, 201)
        self.assertEqual(len(self.client.get("/api/documents").json()["documents"]), 2)
        self.assertTrue(self.upload("/api/verify").json()["verified"])
        self.assertTrue(self.upload("/api/verify", make_pdf("Second")).json()["verified"])

    def test_invalid_signature_fails_and_cannot_be_silently_replaced(self):
        self.upload("/api/sign")
        for signature in ["not valid base64!!", base64.b64encode(b"\x00" * 384).decode()]:
            with self.subTest(signature_kind=signature[:8]):
                with closing(sqlite3.connect(self.data / "registry.sqlite3")) as connection, connection:
                    connection.execute("UPDATE documents SET signature = ?", (signature,))
                result = self.upload("/api/verify").json()
                self.assertFalse(result["verified"])
                self.assertTrue(result["hash_matches"])
                self.assertFalse(result["signature_valid"])
                self.assertEqual(self.upload("/api/sign").status_code, 409)

    def test_non_pdf_and_disguised_files_are_rejected(self):
        cases = [
            ("document.txt", self.pdf, "application/pdf"),
            ("fake.pdf", b"This is not a PDF.", "application/pdf"),
            ("fake.pdf", b"%PDF-1.4\nincomplete", "application/pdf"),
            ("fake.pdf", b"plain text\n%%EOF\n", "application/pdf"),
            ("document.pdf", self.pdf, "text/plain"),
        ]
        for endpoint in ["/api/sign", "/api/verify"]:
            for filename, content, content_type in cases:
                with self.subTest(endpoint=endpoint, filename=filename, content_type=content_type):
                    self.assertEqual(
                        self.upload(endpoint, content, filename, content_type).status_code,
                        415,
                    )
        self.assertEqual(self.client.get("/api/documents").json()["documents"], [])

    def test_empty_file_is_rejected(self):
        for endpoint in ["/api/sign", "/api/verify"]:
            self.assertEqual(self.upload(endpoint, b"").status_code, 400)

    def test_generic_binary_mime_is_accepted_for_a_pdf(self):
        response = self.upload("/api/sign", content_type="application/octet-stream")
        self.assertEqual(response.status_code, 201)

    def test_exact_size_limit_is_accepted(self):
        content = sized_pdf(MAX_FILE_SIZE)
        self.assertEqual(len(content), MAX_FILE_SIZE)
        self.assertEqual(self.upload("/api/sign", content).status_code, 201)
        self.assertTrue(self.upload("/api/verify", content).json()["verified"])

    def test_one_byte_over_limit_is_rejected(self):
        content = sized_pdf(MAX_FILE_SIZE + 1)
        for endpoint in ["/api/sign", "/api/verify"]:
            self.assertEqual(self.upload(endpoint, content).status_code, 413)
        self.assertEqual(self.client.get("/api/documents").json()["documents"], [])

    def test_oversized_requests_are_rejected_with_and_without_content_length(self):
        for endpoint in ["/api/sign", "/api/verify"]:
            response = self.client.post(
                endpoint, content=b"",
                headers={
                    **HEADERS,
                    "Content-Type": "multipart/form-data; boundary=test",
                    "Content-Length": str(MAX_REQUEST_SIZE + 1),
                },
            )
            self.assertEqual(response.status_code, 413)
            # A generator produces a request without Content-Length.
            def chunks():
                yield b"--test\r\nContent-Disposition: form-data; name=\"file\"; filename=\"big.pdf\"\r\nContent-Type: application/pdf\r\n\r\n%PDF-1.4\n"
                for _ in range((MAX_REQUEST_SIZE // 65536) + 1):
                    yield b"x" * 65536
                yield b"\n%%EOF\n\r\n--test--\r\n"
            response = self.client.post(
                endpoint, content=chunks(),
                headers={**HEADERS, "Content-Type": "multipart/form-data; boundary=test"},
            )
            self.assertNotIn("content-length", response.request.headers)
            self.assertEqual(response.status_code, 413, response.text)

    def test_missing_multiple_and_malformed_uploads(self):
        for endpoint in ["/api/sign", "/api/verify"]:
            with self.subTest(endpoint=endpoint):
                self.assertEqual(self.client.post(endpoint, headers=HEADERS).status_code, 415)
                response = self.client.post(
                    endpoint, files={"wrong": ("test.pdf", self.pdf, "application/pdf")},
                    headers=HEADERS,
                )
                self.assertEqual(response.status_code, 400)
                response = self.client.post(
                    endpoint,
                    files=[
                        ("file", ("one.pdf", self.pdf, "application/pdf")),
                        ("file", ("two.pdf", self.pdf, "application/pdf")),
                    ], headers=HEADERS,
                )
                self.assertEqual(response.status_code, 400)
                response = self.client.post(
                    endpoint, content=b"broken",
                    headers={**HEADERS, "Content-Type": "multipart/form-data"},
                )
                self.assertEqual(response.status_code, 400)
                response = self.client.post(
                    endpoint,
                    content=b"--test\r\nContent-Disposition: form-data; name=\"file\"; filename=\"bad.pdf\"\r\n\r\n%PDF-1.4\ntruncated",
                    headers={**HEADERS, "Content-Type": "multipart/form-data; boundary=test"},
                )
                self.assertEqual(response.status_code, 400)

    def test_filename_paths_are_not_used_for_storage(self):
        response = self.upload("/api/sign", filename="../../outside.pdf")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["document"]["filename"], "outside.pdf")
        files = {path.relative_to(self.data).as_posix() for path in self.data.rglob("*") if path.is_file()}
        self.assertEqual(files, {"registry.sqlite3", "keys/private_key.pem", "keys/public_key.pem"})

    def test_filename_length_and_control_characters_are_rejected(self):
        self.assertEqual(self.upload("/api/sign", filename="a" * 252 + ".pdf").status_code, 400)
        # Send the raw header: HTTP clients percent-encode control characters
        # in filenames, so the ordinary files= API cannot exercise this case.
        body = (
            b'--test\r\nContent-Disposition: form-data; name="file"; filename="bad\x01.pdf"\r\n'
            b"Content-Type: application/pdf\r\n\r\n" + self.pdf + b"\r\n--test--\r\n"
        )
        response = self.client.post(
            "/api/sign", content=body,
            headers={**HEADERS, "Content-Type": "multipart/form-data; boundary=test"},
        )
        self.assertEqual(response.status_code, 400)

    def test_truncated_upload_closes_temporary_file(self):
        opened = []

        def track_file(*args, **kwargs):
            handle = tempfile.SpooledTemporaryFile(*args, **kwargs)
            opened.append(handle)
            return handle

        body = (
            b'--test\r\nContent-Disposition: form-data; name="file"; filename="partial.pdf"\r\n\r\n'
            + b"%PDF-1.4\n" + b"x" * (2 * 1024 * 1024)
        )
        try:
            with patch("starlette.formparsers.SpooledTemporaryFile", side_effect=track_file):
                response = self.client.post(
                    "/api/sign", content=body,
                    headers={**HEADERS, "Content-Type": "multipart/form-data; boundary=test"},
                )
            self.assertEqual(response.status_code, 400)
            self.assertTrue(opened)
            self.assertTrue(all(handle.closed for handle in opened))
        finally:
            for handle in opened:
                handle.close()

    def test_keys_and_records_survive_restart(self):
        self.upload("/api/sign")
        private_before = (self.data / "keys" / "private_key.pem").read_bytes()
        with TestClient(create_app(self.data), base_url=BASE_URL) as reopened:
            response = reopened.post(
                "/api/verify", files={"file": ("same.pdf", self.pdf, "application/pdf")},
                headers=HEADERS,
            )
            self.assertTrue(response.json()["verified"])
        self.assertEqual(private_before, (self.data / "keys" / "private_key.pem").read_bytes())

    def test_missing_keys_do_not_regenerate_over_an_existing_registry(self):
        self.upload("/api/sign")
        for path in (self.data / "keys").iterdir():
            path.unlink()
        with self.assertRaisesRegex(RuntimeError, "registry contains documents"):
            with TestClient(create_app(self.data), base_url=BASE_URL):
                pass
        self.assertFalse((self.data / "keys" / "private_key.pem").exists())

    def test_incomplete_mismatched_and_corrupt_keys_stop_startup(self):
        public_path = self.data / "keys" / "public_key.pem"
        original_public = public_path.read_bytes()
        public_path.unlink()
        with self.assertRaisesRegex(RuntimeError, "incomplete"):
            with TestClient(create_app(self.data), base_url=BASE_URL):
                pass
        other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public_path.write_bytes(other_key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        ))
        with self.assertRaisesRegex(RuntimeError, "do not match"):
            with TestClient(create_app(self.data), base_url=BASE_URL):
                pass
        public_path.write_bytes(original_public)
        (self.data / "keys" / "private_key.pem").write_bytes(b"corrupt")
        with self.assertRaisesRegex(RuntimeError, "Cannot read"):
            with TestClient(create_app(self.data), base_url=BASE_URL):
                pass

    def test_external_origins_and_missing_request_header_are_rejected(self):
        files = {"file": ("test.pdf", self.pdf, "application/pdf")}
        self.assertEqual(self.client.post("/api/sign", files=files).status_code, 403)
        for origin in ["https://example.com", "null", "http://localhost:9999"]:
            response = self.client.post(
                "/api/sign", files=files, headers={**HEADERS, "Origin": origin}
            )
            self.assertEqual(response.status_code, 403)
        response = self.client.post(
            "/api/sign", files=files, headers={**HEADERS, "Origin": BASE_URL}
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            self.client.get("/", headers={"Host": "attacker.example"}).status_code, 400
        )

    def test_storage_error_is_reported_without_a_traceback(self):
        with closing(sqlite3.connect(self.data / "registry.sqlite3")) as connection, connection:
            connection.execute("DROP TABLE documents")
        with self.assertLogs("app.main", level="ERROR"):
            response = self.client.get("/api/documents")
        self.assertEqual(response.status_code, 503)
        self.assertIn("registry is unavailable", response.json()["detail"])
        self.assertNotIn("Traceback", response.text)

    def test_frontend_and_private_file_boundaries(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("DuxDocx", response.text)
        self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
        # Native PDF previews are local blob frames; plugins and external frames stay blocked.
        self.assertIn("frame-src blob:", response.headers["content-security-policy"])
        self.assertIn("object-src 'none'", response.headers["content-security-policy"])
        for path in ["/static/app.js", "/static/styles.css", "/static/favicon.svg"]:
            self.assertEqual(self.client.get(path).status_code, 200)
        for path in ["/data/keys/private_key.pem", "/keys/private_key.pem", "/data/registry.sqlite3", "/docs", "/redoc"]:
            self.assertEqual(self.client.get(path).status_code, 404)
        self.assertNotIn("https://", response.text)
        self.assertNotIn("http://", response.text)


if __name__ == "__main__":
    unittest.main()
