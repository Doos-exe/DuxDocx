"""Disposable conversion process; stdin/stdout stay binary on Windows."""

import base64
import json
import logging
import sys

from app.converter import ConversionError, convert_pdf
from app.uploads import MAX_FILE_SIZE
from app.worker_limits import LIMIT_SETUP_FAILED, MEMORY_ERROR, limit_worker_memory


def main():
    try:
        limit_worker_memory()
    except (OSError, ValueError):
        return LIMIT_SETUP_FAILED
    logging.getLogger("pdfminer").setLevel(logging.ERROR)
    try:
        content = sys.stdin.buffer.read(MAX_FILE_SIZE + 1)
        if len(content) > MAX_FILE_SIZE:
            raise ConversionError("Choose a PDF of 10 MB or smaller.")
        result = convert_pdf(content)
        payload = {"docx": base64.b64encode(result.content).decode("ascii"),
                   "pages": result.pages, "warnings": result.warnings}
    except MemoryError:
        payload = {"error": MEMORY_ERROR}
    except ConversionError as exc:
        payload = {"error": str(exc)}
    sys.stdout.buffer.write(json.dumps(payload, ensure_ascii=True).encode("ascii"))


if __name__ == "__main__":
    sys.exit(main())
