"""Bounded multipart uploads, basic PDF screening, and streaming SHA-256."""

import hashlib
import re
from dataclasses import dataclass

from fastapi import HTTPException, Request
from python_multipart.exceptions import MultipartParseError
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

MAX_FILE_SIZE = 10 * 1024 * 1024
# Multipart boundaries and headers are additional to the actual file limit.
MAX_REQUEST_SIZE = MAX_FILE_SIZE + 64 * 1024
CHUNK_SIZE = 64 * 1024
TOO_LARGE = "PDF files must be 10 MB (10,485,760 bytes) or smaller."


@dataclass(frozen=True)
class PDFUpload:
    filename: str
    digest: bytes
    size_bytes: int
    content: bytes = b""


class _BodyTooLarge(MultiPartException):
    pass


class _PDFMultipartParser(MultiPartParser):
    complete = False

    def on_end(self) -> None:
        self.complete = True


async def read_pdf(request: Request, *, retain_content: bool = False) -> PDFUpload:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].lower()
    if content_type != "multipart/form-data":
        raise HTTPException(415, "Upload one PDF using multipart/form-data.")

    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_size = int(content_length)
        except ValueError as exc:
            raise HTTPException(400, "Invalid Content-Length header.") from exc
        if declared_size < 0:
            raise HTTPException(400, "Invalid Content-Length header.")
        if declared_size > MAX_REQUEST_SIZE:
            raise HTTPException(413, TOO_LARGE)

    async def limited_stream():
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            # Count real bytes BEFORE the multipart parser spools them to disk.
            # Content-Length alone cannot protect chunked or dishonest uploads.
            if received > MAX_REQUEST_SIZE:
                raise _BodyTooLarge(TOO_LARGE)
            yield chunk
        # Raise inside the parser's stream so it closes even unfinished file
        # parts. FormData.close() only knows about fully parsed parts.
        if not parser.complete:
            raise MultiPartException("Incomplete multipart upload.")

    parser = _PDFMultipartParser(
        request.headers, limited_stream(), max_files=1, max_fields=0,
        max_part_size=1024,
    )
    if retain_content:
        # limited_stream enforces this cap before each chunk reaches the spool.
        parser.spool_max_size = MAX_REQUEST_SIZE
    try:
        form = await parser.parse()
    except _BodyTooLarge as exc:
        raise HTTPException(413, TOO_LARGE) from exc
    except (MultiPartException, MultipartParseError) as exc:
        raise HTTPException(400, "Invalid upload. Choose exactly one PDF file.") from exc

    try:
        upload = form.get("file")
        if len(form.multi_items()) != 1 or not isinstance(upload, UploadFile):
            raise HTTPException(400, "Choose one PDF in the 'file' field.")
        # Never use an uploaded filename as a filesystem path.
        filename = (upload.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
        if not filename.lower().endswith(".pdf"):
            raise HTTPException(415, "Only PDF files with a .pdf extension are accepted.")
        if len(filename) > 255 or any(ord(char) < 32 for char in filename):
            raise HTTPException(400, "Use a filename of at most 255 characters without control characters.")
        if upload.content_type not in (None, "", "application/pdf", "application/octet-stream"):
            raise HTTPException(415, "Only PDF files are accepted.")
        if upload.size is not None and upload.size > MAX_FILE_SIZE:
            raise HTTPException(413, TOO_LARGE)

        hasher = hashlib.sha256()
        size = 0
        header = b""
        tail = b""
        content = bytearray()
        while chunk := await upload.read(CHUNK_SIZE):
            size += len(chunk)
            if size > MAX_FILE_SIZE:
                raise HTTPException(413, TOO_LARGE)
            if not header:
                header = chunk[:16]
            tail = (tail + chunk)[-1024:]
            hasher.update(chunk)
            if retain_content:
                content.extend(chunk)

        if size == 0:
            raise HTTPException(400, "The PDF is empty.")
        # Extension and MIME alone are untrusted. Check PDF header and trailer
        # too. This is format screening, NOT a full PDF parser or malware scan.
        if not re.match(rb"%PDF-(?:1\.[0-7]|2\.0)[\r\n \t]", header) or not tail.rstrip().endswith(b"%%EOF"):
            raise HTTPException(415, "The file does not have a valid PDF header and end marker.")
        return PDFUpload(
            filename=filename, digest=hasher.digest(), size_bytes=size,
            content=bytes(content),
        )
    finally:
        # Closes and removes temporary upload spools, including rejected files.
        await form.close()
