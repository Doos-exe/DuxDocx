"""FastAPI application. Run on 127.0.0.1 for this single-user local MVP."""

import logging
import re
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.crypto import load_or_create_keys, sign_digest, verify_digest
from app.conversion import convert_upload
from app.registry import Registry
from app.uploads import PDFUpload, read_pdf

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = Path(__file__).resolve().parent / "static"
logger = logging.getLogger(__name__)


def create_app(data_dir: Path | None = None) -> FastAPI:
    storage = Path(data_dir) if data_dir is not None else PROJECT_ROOT / "data"

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        registry = Registry(storage / "registry.sqlite3")
        try:
            registry.initialize()
            private_key, public_key = load_or_create_keys(
                storage / "keys", allow_create=not registry.has_documents()
            )
        except (OSError, sqlite3.Error) as exc:
            raise RuntimeError(
                "Cannot initialize local storage. Check that the data folder is writable "
                "and that registry.sqlite3 is a valid SQLite database."
            ) from exc
        application.state.registry = registry
        application.state.private_key = private_key
        application.state.public_key = public_key
        yield

    # Disable the default documentation UIs because they load CDN assets.
    application = FastAPI(
        title="DuxDocx", version="0.1.0", lifespan=lifespan,
        docs_url=None, redoc_url=None,
    )
    application.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"]
    )

    @application.middleware("http")
    async def local_browser_protection(request: Request, call_next):
        if request.method in {"POST", "DELETE"}:
            # A custom header requires cross-origin browsers to preflight.
            # With no CORS permission, external sites cannot use this signer.
            origin = request.headers.get("origin")
            expected_origin = str(request.base_url).rstrip("/")
            if request.headers.get("x-duxdocx-request") != "1" or (
                origin is not None and origin != expected_origin
            ):
                response = JSONResponse(
                    {"detail": "Submit requests from the local DuxDocx page."},
                    status_code=403,
                )
            else:
                response = await call_next(request)
        else:
            response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "connect-src 'self'; img-src 'self'; object-src 'none'; frame-src blob:; "
            "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    @application.exception_handler(sqlite3.Error)
    async def database_error(_request: Request, exc: sqlite3.Error):
        logger.error("Local registry operation failed", exc_info=exc)
        return JSONResponse(
            {"detail": "The local registry is unavailable. Check disk space and folder permissions."},
            status_code=503,
        )

    @application.exception_handler(OSError)
    async def storage_error(_request: Request, exc: OSError):
        logger.error("Local file operation failed", exc_info=exc)
        return JSONResponse(
            {"detail": "Local file processing failed. Check disk space and folder permissions."},
            status_code=503,
        )

    @application.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC_DIR / "index.html")

    @application.get("/database", include_in_schema=False)
    def database():
        return FileResponse(STATIC_DIR / "database.html")

    @application.delete("/api/documents/{sha256}")
    def delete_document(sha256: str, request: Request):
        if not re.fullmatch(r"[0-9a-f]{64}", sha256):
            raise HTTPException(400, "Invalid document fingerprint.")
        if not request.app.state.registry.delete(sha256):
            raise HTTPException(404, "Document not found in the local registry.")
        return {"message": "Document removed from the local registry."}

    @application.get("/api/documents")
    def documents(request: Request):
        return {"documents": request.app.state.registry.recent()}

    def register_pdf(request: Request, upload: PDFUpload) -> JSONResponse:
        state = request.app.state
        sha256 = upload.digest.hex()
        signature = sign_digest(state.private_key, upload.digest)
        document, created = state.registry.register(
            sha256, signature, upload.filename, upload.size_bytes
        )
        # Re-uploading must not silently overwrite a damaged stored signature.
        if not verify_digest(state.public_key, upload.digest, document.signature):
            raise HTTPException(
                409, "This hash already exists with an invalid signature. "
                "Restore your trusted registry and key backup."
            )
        return JSONResponse(
            {
                "message": "Document signed." if created else "Document already registered.",
                "already_registered": not created,
                "document": document.metadata(),
            },
            status_code=201 if created else 200,
        )

    @application.post("/api/sign")
    async def sign(request: Request):
        upload = await read_pdf(request)
        return await run_in_threadpool(register_pdf, request, upload)

    def verify_pdf(request: Request, upload: PDFUpload) -> dict:
        state = request.app.state
        document = state.registry.find(upload.digest.hex())
        if document is None:
            return {
                "verified": False,
                "message": "Verification failed.",
                "reason": "No matching hash is registered. This file was changed or has never been signed here.",
                "hash_matches": False,
                "signature_valid": None,
                "sha256": upload.digest.hex(),
                "document": None,
            }
        signature_valid = verify_digest(
            state.public_key, upload.digest, document.signature
        )
        return {
            "verified": signature_valid,
            "message": "Verified" if signature_valid else "Verification failed.",
            "reason": (
                "The file matches a registered SHA-256 hash and its RSA signature is valid."
                if signature_valid else
                "The file hash matches, but the stored signature is invalid for this local key."
            ),
            "hash_matches": True,
            "signature_valid": signature_valid,
            "sha256": upload.digest.hex(),
            "document": document.metadata(),
        }

    @application.post("/api/verify")
    async def verify(request: Request):
        upload = await read_pdf(request)
        return await run_in_threadpool(verify_pdf, request, upload)

    @application.post("/api/convert")
    async def convert(request: Request):
        upload = await read_pdf(request, retain_content=True)
        return await run_in_threadpool(convert_upload, upload)

    application.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return application


app = create_app()
