# DuxDocx

A local-first PDF signing and verification MVP built with Python, FastAPI,
Uvicorn, cryptography, python-multipart, SQLite, and plain HTML/CSS/JavaScript.

Sign an original PDF to record its SHA-256 hash and RSA signature. Upload it
again to see **Verified** or **Verification failed.** All document processing
happens on your computer; the application does not contact external services.

## Requirements

- Windows with Python **3.11 or newer** and the Python launcher (check with
  `py --version`).
- VS Code and Microsoft's Python extension.
- Internet access for the initial package installation only. After installation,
  the application works offline.

## Run in VS Code on Windows

1. Open this repository folder in VS Code using **File > Open Folder**. The
   folder should contain this README and `requirements.txt`.
2. Open **Terminal > New Terminal** and choose **PowerShell**.
3. Run these commands from the repository root:

   ```powershell
   py -3 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```

4. Open **http://127.0.0.1:8000** in your browser. The first launch creates the
   RSA key pair and SQLite registry inside `data/`.
5. In VS Code, press **Ctrl+Shift+P**, run **Python: Select Interpreter**, and
   select `.venv\Scripts\python.exe` (use **Enter interpreter path** if needed).
6. Keep the terminal running while using the page. Press **Ctrl+C** to stop.

The commands use the virtual environment's Python directly, so activation and
PowerShell execution-policy changes are unnecessary. On subsequent launches,
run only the Uvicorn command. If port 8000 is busy, use `--port 8001` and open
http://127.0.0.1:8001 instead.

Optional development reload:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload --reload-dir app
```

Keep this MVP bound to **127.0.0.1** and use a single server worker. It is a
single-user local tool, with no accounts or network deployment configuration.

## Use the application

Scroll down from the landing page to **About** for an animated walkthrough.
The logo moves into the fixed header as you scroll; reduced-motion preferences
are respected. Use **Sign** to jump to the document tools, **Database** for the
local registry, or **Docx** for a short guide to supported documents.

1. In **Sign a Document**, choose or drop a trusted original PDF, review its
   preview, and click **Sign**. The original file is not modified.
2. In **Verify a Document**, choose or drop a PDF, then click **Verify**.
3. **Verified** means its exact bytes match a hash in the local registry and
   the associated signature validates against the local public key.
4. **Verification Failed** means no hash matches, or the stored signature is
   invalid. No match can mean either changed contents or an unregistered file;
   the app cannot distinguish those cases from the uploaded file alone.

Results appear in the upload panel: green for a successful match, red for a
failed match or an upload error. Use **Choose another File** to start again.
PDF previews use your browser's local PDF viewer; an **Open PDF in a new tab**
link is available if embedded previews are unsupported. No document is sent to
the local server until you click **Sign** or **Verify**.

Renaming a file does not change its hash. Signing identical bytes again returns
the original record without overwriting its signature, filename, or timestamp.
Different files can share a filename because records are identified by hash.

The local registry displays the 50 most recent records. Timestamps are stored
in UTC and shown in the browser's local timezone.

## File validation and privacy

- Both endpoints accept one PDF of at most **10 MB**, defined here as
  **10,485,760 bytes (10 MiB)**.
- The server checks the extension, supplied MIME type, PDF version header, and
  final `%%EOF` marker. Empty, oversized, and incorrectly formatted uploads
  receive useful errors. The browser also checks extension and size.
- These checks are basic format screening, not a complete PDF parser or malware
  scan. Do not treat a signature as proof that a PDF is safe to open.
- Request bytes are counted before multipart parsing, including uploads without
  a Content-Length header. A separate file-size check enforces the exact limit.
- Uploaded filenames are metadata only and are never used as storage paths.
- PDFs are read in chunks. The multipart parser may temporarily spool a file
  to the operating system's local temporary folder; these handles are closed
  after processing. No permanent uploaded PDF is retained by DuxDocx.
- No cloud, telemetry, external fonts, or CDN assets are used at runtime.
  The standard FastAPI documentation pages are disabled to avoid CDN requests.

## How signing works

1. SHA-256 hashes the exact PDF bytes, including metadata and whitespace.
2. A locally generated **3072-bit RSA** private key signs that digest using
   **RSA-PSS**, **MGF1/SHA-256**, and a 32-byte salt. The cryptography library's
   `Prehashed` API prevents hashing the digest twice.
3. SQLite stores the hexadecimal hash, Base64 signature, original filename,
   byte count, and UTC registration time.
4. Verification looks up the hash and uses the public key to verify the stored
   signature. A matching hash alone never produces **Verified**.

This is a **detached local signature**, not an embedded PDF/Adobe Acrobat
signature or a certificate-based identity check. It establishes a match to this
local registry. It does not prove authorship, legal authenticity, or that the
contents are true. Filenames and timestamps are descriptive metadata and are
not covered by the PDF signature.

Anyone who controls the private key can sign another document. Anyone who can
replace the keys and registry controls the local trust source; this MVP does
not provide a tamper-proof audit log.

## Local keys and backup

```text
data/                         # Created on first launch; ignored by Git
  keys/
    private_key.pem           # Secret; never share or commit
    public_key.pem
  registry.sqlite3
```

The private key is **unencrypted on disk** to keep local startup simple.
File creation requests owner-only permissions on POSIX; on Windows,
permissions come from the containing folder's ACL. Keep the project and
backups in a folder accessible only to your Windows account. Git ignores are
not access control.

Stop the server before backing up the complete `data/` folder to a private
local location. Keep keys and registry together. Do not delete or replace
individual key files: existing signatures depend on the original pair.
If keys are missing, corrupted, or mismatched, startup stops with an error
instead of silently replacing them. Restore the original backup. If both keys
are absent but the registry already contains documents, new keys are not
generated.

Generated keys, databases, temporary upload folders, and PDFs are excluded by
`.gitignore`. Do not force-add them to Git.

## Project structure

```text
app/
  __init__.py
  main.py                     # FastAPI routes, startup, local browser safeguards
  crypto.py                   # RSA key lifecycle and signing/verification
  registry.py                 # SQLite metadata registry
  uploads.py                  # Bounded upload parsing, PDF screening, SHA-256
  static/
    index.html
    styles.css
    app.js
    favicon.svg
tests/
  test_app.py                 # Synthetic PDFs and disposable test storage
.gitignore
requirements.txt              # Runtime dependencies
requirements-dev.txt          # Runtime dependencies plus the HTTP test client
README.md
data/                         # Generated at runtime, never committed
```

## API

| Method | Path | Purpose |
| --- | --- | --- |
| GET | / | Local frontend |
| GET | /api/documents | Up to 50 recent records (no signatures or keys) |
| POST | /api/sign | Sign the multipart file field named `file` |
| POST | /api/verify | Verify the multipart file field named `file` |

Upload requests require the header `X-DuxDocx-Request: 1`; the frontend adds
it automatically. Browser uploads must originate from the same local origin.
CORS is not enabled, and unrecognized Host headers are rejected.

Example using Windows curl:

```powershell
curl.exe -H "X-DuxDocx-Request: 1" -F "file=@C:\path\document.pdf;type=application/pdf" http://127.0.0.1:8000/api/sign
curl.exe -H "X-DuxDocx-Request: 1" -F "file=@C:\path\document.pdf;type=application/pdf" http://127.0.0.1:8000/api/verify
```

Signing returns HTTP 201 for a new record or 200 for an identical existing
record. Verification returns HTTP 200 with `verified: true/false`; inspect
that Boolean, not just the HTTP status. Invalid uploads use 400/415, oversized
uploads use 413, disallowed requests use 403, a damaged duplicate signature
uses 409, and local storage errors use 503.

## Checks

From the repository root:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m compileall -q app tests
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Tests create synthetic PDF data and disposable keys and databases in a local
temporary directory. They do not use or modify your real registry or documents.
Coverage includes signing, independent RSA verification, changed and unknown
files, duplicate handling, invalid signatures, restart persistence, missing or
corrupted keys, non-PDF files, exact size boundaries, streamed size limits,
local browser protections, and storage errors.

If Node.js is available, JavaScript syntax can also be checked without installing
any frontend dependencies:

```powershell
node --check app/static/app.js
```

## Reference

The signing implementation follows the
[cryptography RSA documentation](https://cryptography.io/en/latest/hazmat/primitives/asymmetric/rsa/).
Multipart uploads use Starlette's parser and python-multipart; FastAPI's
[file upload guide](https://fastapi.tiangolo.com/tutorial/request-files/) explains
the underlying upload behavior.
