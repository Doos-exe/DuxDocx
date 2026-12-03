"""Bound conversion time and allow only one local conversion at a time."""

import base64
import json
from pathlib import Path
import subprocess
import sys
from threading import Lock
from urllib.parse import quote

from fastapi import HTTPException
from fastapi.responses import Response

from app.converter import DOCX_MEDIA_TYPE
from app.uploads import PDFUpload

CONVERSION_TIMEOUT = 45
_conversion_lock = Lock()


def convert_upload(upload: PDFUpload) -> Response:
    if not _conversion_lock.acquire(blocking=False):
        raise HTTPException(429, "Another PDF is being converted. Wait for it to finish and try again.")
    try:
        try:
            process = subprocess.run(
                [sys.executable, "-m", "app.conversion_worker"],
                cwd=Path(__file__).resolve().parent.parent,
                input=upload.content, capture_output=True, timeout=CONVERSION_TIMEOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as exc:
            # subprocess.run kills and waits for the timed-out child. A thread
            # timeout alone would leave the parser running in the web server.
            raise HTTPException(422, "This PDF took too long to convert. Try a smaller or simpler PDF.") from exc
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
    finally:
        _conversion_lock.release()
