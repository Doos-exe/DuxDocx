# DuxDocx

A local-first PDF signing and verification MVP built with Python, FastAPI,
Uvicorn, cryptography, python-multipart, SQLite, and plain HTML/CSS/JavaScript.
Includes a custom local PDF-to-DOCX converter using pdfminer.six for PDF parsing.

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

## Open the system after setup

Once Python, the virtual environment, and the required packages are installed,
follow these steps each time you want to open DuxDocx. You do not need to
create the virtual environment or install the packages again.

1. Open the project folder in **VS Code**. Choose the folder containing
   `README.md`, `requirements.txt`, `app/`, and `.venv/`.
2. Open **Terminal > New Terminal** and choose **PowerShell**. Make sure the
   terminal is in that same project folder. Run `Get-ChildItem` to check its
   contents. If you only see another `DuxDocx` folder, enter it first:

   ```powershell
   cd .\DuxDocx
   ```

   Run `Get-ChildItem` again and confirm that `app/`, `.venv/`, and
   `requirements.txt` are listed before continuing.
3. Start the system by running:

   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```

4. Wait until the terminal displays **Application startup complete**, then open
   **http://127.0.0.1:8000** in your browser.
5. Keep the terminal open while using the system. To stop it, return to the
   terminal and press **Ctrl+C**. Repeat these steps to open it again later.

If PowerShell reports that `.\.venv\Scripts\python.exe` is not recognized,
check the terminal's current folder using the steps above. The `(.venv)`
prefix in the prompt shows that an environment was activated; it does not mean
the terminal is currently in the project folder. The startup command looks for
`.venv` inside the terminal's current folder.

If you have downloaded the project but have not installed its requirements,
complete [Run in VS Code on Windows](#run-in-vs-code-on-windows) first.

## Use the application

Open **About** for the verification walkthrough. On wider screens the wordmark
moves into the fixed header as you scroll. The interface respects reduced-motion
preferences. Use **Sign** for the document tools, **Database** for the local
registry, or **PDF to Word** to convert PDF text into an editable Word document.

1. In **Sign a document**, choose or drop a trusted original PDF, review its
   preview, and click **Sign**. The original file is not modified.
2. In **Verify a document**, choose or drop a PDF, then click **Verify**.
3. **Verified** means its exact bytes match a hash in the local registry and
   the associated signature validates against the local public key.
4. **Verification Failed** means no hash matches, or the stored signature is
   invalid. No match can mean either changed contents or an unregistered file;
   the app cannot distinguish those cases from the uploaded file alone.

Results appear in the upload panel: green for a successful match, red for a
failed match or an upload error. Use **Choose another PDF** to start again.
Signing and verification show a preview in the browser's local PDF viewer.
In **PDF to Word**, the filename and size appear first. Use **Preview PDF in
a new tab** if you want to open it. Choosing a file sends no document bytes
to the local server until you click **Sign**, **Verify**, or **Convert to Word**.

Renaming a file does not change its hash. Signing identical bytes again returns
the original record without overwriting its signature, filename, or timestamp.
Different files can share a filename because records are identified by hash.

Open **Database** to view all local registry records. Use **Refresh** to reload
the list. To remove a record, select **Delete** and confirm. This removes the
signature and fingerprint from the local registry, so the PDF will no longer
verify here unless it is signed again. The original PDF is not deleted.
Timestamps are stored in UTC and shown in the browser's local timezone.

## Convert PDF to Word

Install the updated requirements in the project environment and restart DuxDocx after upgrading.
One conversion combines editable text and simple tables with the original page artwork.
Body text flows in Word paragraphs and tables sit inline with the text. PDF coordinates guide
indentation, spacing, and column widths. Visible artwork is cropped to its content
and inserted inline. Blank artwork is discarded. Images render locally at up to
180 dpi, with an 8-megapixel limit per page and a 24 MiB total limit for pictures.

1. Open **PDF to Word**, choose or drop a PDF, and click **Convert to Word**.
2. When **Word file ready** appears, click **Download DOCX**.
3. Open the downloaded file in Word or another DOCX editor and review the result.

Conversion is free and runs offline after the initial setup. **pdfminer.six**
reads selectable text, font properties, and drawing coordinates. DuxDocx joins
wrapped lines, detects larger headings, and writes editable Word paragraphs
and tables with Python's standard library. No account, API key, subscription,
or installation of Microsoft Word is required.

Simple tables with continuous horizontal and vertical borders become Word
tables. They keep their row and column order, blank cells, relative column
widths, and basic text styling. Repeated aligned rows of short entries can also
form a borderless Word table. Rectangular merged headers and row labels become native
Word cell merges. Unusually dense or irregular grids may need editing.

The converter preserves basic font sizes, bold, italics, and source page
boundaries and sizes. Word uses the extracted font family when available on the viewing computer. Lists remain plain
text. Text may reflow after editing, especially when a font is unavailable.
For clearly ruled tables embedded in pictures, DuxDocx reads the cells locally
with Tesseract and its bundled English model. It replaces the pictured grid when
the cell text can be recovered and keeps the surrounding artwork. Review the OCR
results, especially numbers. An uncertain value can remain as a small picture inside
its cell. If the overall grid cannot be recovered, the region remains an inline picture.
Password-protected and encrypted PDFs are unsupported.

Conversion accepts up to **10 MB**, **50 pages**, and **500,000 extracted
characters**. One upload occupies the converter at a time. The upload has a
**30-second deadline** and the separate conversion worker has a **45-second
timeout**. On Windows and Linux the operating system also limits the worker to
**512 MiB**. Files that exceed the conversion limits receive an error.
The exported DOCX contains generated text, styling, and table structure.
PDF scripts, attachments, and external relationships are excluded.

No conversion record is added to the signing registry. Uploads and generated
DOCX files are not permanently saved by the server; only your browser's
download saves the result. The DOCX is a new file and does not carry the
original PDF's registered signature.

## File validation and privacy

- All upload endpoints accept one PDF of at most **10 MB**, defined here as
  **10,485,760 bytes (10 MiB)**.
- The server checks the extension, supplied MIME type, PDF version header, and
  final `%%EOF` marker. Empty, oversized, and incorrectly formatted uploads
  receive useful errors. The browser also checks extension and size.
- These checks are basic format screening, not a complete PDF parser or malware
  scan. Do not treat a signature as proof that a PDF is safe to open.
- Request bytes are counted before multipart parsing, including uploads without
  a Content-Length header. A separate file-size check enforces the exact limit.
- Uploaded filenames are metadata only and are never used as storage paths.
- The converter reads its bounded upload in memory, including files above the
  multipart parser's usual spooling threshold. Signing and verification may use
  a local temporary file, which the parser closes after processing.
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
  converter.py                # Paragraph reconstruction, cell contents, DOCX writer
  table_layout.py             # Bordered grid and cell recognition
  conversion.py               # Conversion process, timeout, download response
  conversion_worker.py        # Disposable local converter process
  worker_limits.py            # OS-enforced memory limit for the converter
  static/
    index.html
    styles.css
    app.js
    favicon.svg
tests/
  test_app.py                 # Synthetic PDFs and disposable test storage
  test_converter.py           # Real PDF conversion, DOCX contents, API errors
  browser_converter.mjs       # Optional Chrome upload/download smoke check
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
| GET | /api/documents | All records (no signatures or keys) |
| DELETE | /api/documents/{sha256} | Remove a record by its SHA-256 fingerprint |
| POST | /api/sign | Sign the multipart file field named `file` |
| POST | /api/verify | Verify the multipart file field named `file` |
| POST | /api/convert | Convert the multipart `file` PDF into a DOCX download |

Upload and delete requests require the header `X-DuxDocx-Request: 1`; the frontend adds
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

Conversion returns HTTP 200 with the DOCX MIME type and an attachment filename.
`X-DuxDocx-Pages` contains the source page count; `X-DuxDocx-Warnings` is a JSON
array of review notes. Unsupported/unreadable PDFs and conversion timeouts use
422. An already-busy converter returns 429 before reading the upload. An upload
timeout returns 408. If the worker cannot apply its configured OS memory limit,
the local service returns 503. Upload validation uses the same 400/403/413/415
responses as the signing tools.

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
Conversion checks cover extracted text/styles, paragraph joining, DOCX package
structure, editable tables and text fallback, page boundaries, mixed/scanned
documents, size/page/text limits, in-memory upload handling, worker memory
limits, download headers, malformed PDFs, timeout recovery, and registry isolation.

If Node.js is available, JavaScript syntax can also be checked without installing
any frontend dependencies:

```powershell
node --check app/static/app.js
```

On Windows with Node 22+ and Chrome installed, run the optional browser check:

```powershell
node tests/browser_converter.mjs
```

It starts a temporary local server and headless Chrome, tests conversion,
download, scanned pages, editable tables, and mobile layout, then stops both.
The printed temporary folder contains synthetic test PDFs, the downloaded DOCX,
and a mobile screenshot for inspection. It never uses the real `data/` folder.

## Reference

The signing implementation follows the
[cryptography RSA documentation](https://cryptography.io/en/latest/hazmat/primitives/asymmetric/rsa/).
Multipart uploads use Starlette's parser and python-multipart; FastAPI's
[file upload guide](https://fastapi.tiangolo.com/tutorial/request-files/) explains
the underlying upload behavior.
PDF parsing uses [pdfminer.six](https://github.com/pdfminer/pdfminer.six),
whose [layout documentation](https://pdfminersix.readthedocs.io/en/latest/topic/converting_pdf_to_text.html)
describes the text boxes, lines, and characters consumed by our converter.
