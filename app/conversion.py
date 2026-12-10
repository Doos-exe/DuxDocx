"""Bound conversion time and allow only one local conversion at a time."""

import base64
import json
from pathlib import Path
import subprocess
import sys
from threading import Lock
from urllib.parse import quote

from anyio import fail_after
from fastapi import HTTPException, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from app.converter import DOCX_MEDIA_TYPE
from app.uploads import PDFUpload, read_pdf
from app.worker_limits import LIMIT_SETUP_FAILED

UPLOAD_TIMEOUT = 30
CONVERSION_TIMEOUT = 45
_conversion_lock = Lock()


async def convert_upload(request: Request) -> Response:
    # Reserve the slot before accepting any document bytes into memory.
    if not _conversion_lock.acquire(blocking=False):
        raise HTTPException(429, "Another PDF is being converted. Wait for it to finish and try again.")
    try:
        try:
            with fail_after(UPLOAD_TIMEOUT):
                upload = await read_pdf(request, retain_content=True)
        except TimeoutError as exc:
            raise HTTPException(408, "The PDF upload took too long. Try uploading it again.") from exc
        return await run_in_threadpool(_convert, upload)
    finally:
        _conversion_lock.release()


def _convert(upload: PDFUpload) -> Response:
    try:
        process = subprocess.run(
            [sys.executable, "-B", "-m", "app.conversion_worker"],
            cwd=Path(__file__).resolve().parent.parent,
            input=upload.content, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=CONVERSION_TIMEOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        # subprocess.run kills and waits for the timed-out child.
        raise HTTPException(422, "This PDF took too long to convert. Try a smaller or simpler PDF.") from exc
    if process.returncode == LIMIT_SETUP_FAILED:
        raise HTTPException(503, "The local converter could not apply its memory limit.")
    if process.returncode:
        raise HTTPException(422, "This PDF could not be converted. Try exporting a new copy.")
    try:
        payload = json.loads(process.stdout)
        if "error" in payload:
            raise HTTPException(422, payload["error"])
        content = base64.b64decode(payload["docx"], validate=True)
        pages = str(payload["pages"])
        warnings = json.dumps(payload["warnings"], ensure_ascii=True)
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(500, "The converter returned an invalid result. Please try again.") from exc
    filename = (upload.filename[:-4].strip() or "converted") + ".docx"
    return Response(content, media_type=DOCX_MEDIA_TYPE, headers={
        "Content-Disposition": "attachment; filename=converted.docx; filename*=UTF-8''" + quote(filename, safe=""),
        "X-DuxDocx-Pages": pages,
        "X-DuxDocx-Warnings": warnings,
    })
