"use strict";

const MAX_FILE_SIZE = 10 * 1024 * 1024;

function element(tag, text, className) {
  const node = document.createElement(tag);
  // Filenames and server messages are untrusted text, never HTML.
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function formatSize(bytes) {
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
  return (bytes / (1024 * 1024)).toFixed(2) + " MB";
}

function formatDate(value) {
  return new Date(value).toLocaleString(undefined, {
    year: "numeric", month: "short", day: "numeric",
    hour: "2-digit", minute: "2-digit",
  });
}

function showResult(target, title, message, success, details = []) {
  target.replaceChildren(element("h3", title), element("p", message));
  target.className = "result " + (success ? "result--success" : "result--error");
  if (details.length) {
    const list = element("dl");
    for (const [label, value, className] of details) {
      list.append(element("dt", label), element("dd", value, className));
    }
    target.append(list);
  }
  target.hidden = false;
}

function validateFile(file) {
  if (!file) return "Choose a PDF first.";
  if (!file.name.toLowerCase().endsWith(".pdf")) return "Only PDF files are accepted.";
  if (file.size === 0) return "The PDF is empty.";
  if (file.size > MAX_FILE_SIZE) return "The PDF must be 10 MB (10,485,760 bytes) or smaller.";
  return null;
}

async function requestJSON(url, options = {}) {
  let response;
  try {
    response = await fetch(url, { ...options, credentials: "same-origin", cache: "no-store" });
  } catch {
    throw new Error("Cannot reach DuxDocx. Check that the local server is running and try again.");
  }
  let data;
  try {
    data = await response.json();
  } catch {
    throw new Error("The server returned an unexpected response. Check the VS Code terminal.");
  }
  if (!response.ok) {
    throw new Error(typeof data.detail === "string" ? data.detail : "The request could not be processed.");
  }
  return data;
}

async function loadRegistry() {
  const status = document.getElementById("registry-status");
  const table = document.getElementById("registry-table-wrap");
  const body = document.getElementById("registry-body");
  const refresh = document.getElementById("refresh-registry");
  refresh.disabled = true;
  try {
    const { documents } = await requestJSON("/api/documents");
    body.replaceChildren();
    for (const record of documents) {
      const row = element("tr");
      row.append(
        element("td", record.filename),
        element("td", record.sha256, "hash"),
        element("td", formatDate(record.created_at)),
        element("td", formatSize(record.size_bytes)),
      );
      body.append(row);
    }
    table.hidden = documents.length === 0;
    status.hidden = documents.length !== 0;
    status.textContent = "No documents registered yet. Sign your first PDF to create a local record.";
  } catch (error) {
    table.hidden = true;
    status.hidden = false;
    status.textContent = error.message;
  } finally {
    refresh.disabled = false;
  }
}

for (const action of ["sign", "verify"]) {
  const form = document.getElementById(action + "-form");
  const input = document.getElementById(action + "-file");
  const result = document.getElementById(action + "-result");
  const selection = document.getElementById(action + "-selection");

  input.addEventListener("change", () => {
    result.hidden = true;
    const file = input.files[0];
    selection.textContent = file ? file.name + " · " + formatSize(file.size) : "Choose a PDF.";
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const file = input.files[0];
    const validationError = validateFile(file);
    if (validationError) {
      showResult(result, action === "verify" ? "Verification failed." : "Unable to sign", validationError, false);
      return;
    }

    const button = form.querySelector("button[type=submit]");
    const originalLabel = button.textContent;
    button.disabled = true;
    input.disabled = true;
    form.setAttribute("aria-busy", "true");
    button.textContent = action === "sign" ? "Signing…" : "Verifying…";
    result.hidden = true;
    const body = new FormData();
    body.append("file", file);

    try {
      const data = await requestJSON("/api/" + action, {
        method: "POST",
        headers: { "X-DuxDocx-Request": "1" },
        body,
      });
      if (action === "sign") {
        const record = data.document;
        showResult(
          result,
          data.already_registered ? "Already registered" : "Document signed",
          data.already_registered
            ? "These exact file contents already have a record. The original record was kept."
            : "The signature and fingerprint are saved in your local registry.",
          true,
          [
            ["Registered filename", record.filename],
            ["SHA-256", record.sha256, "hash"],
            ["Registered", formatDate(record.created_at)],
          ],
        );
        await loadRegistry();
      } else {
        const details = [
          ["Hash match", data.hash_matches ? "Matches a registered file" : "No matching record"],
          ["RSA signature", data.signature_valid === null ? "Not checked — no matching record" : data.signature_valid ? "Valid" : "Invalid"],
          ["SHA-256", data.sha256, "hash"],
        ];
        if (data.document) {
          details.push(["Registered filename", data.document.filename]);
          details.push(["Registered", formatDate(data.document.created_at)]);
        }
        showResult(result, data.message, data.reason, data.verified, details);
      }
    } catch (error) {
      showResult(result, action === "verify" ? "Verification failed." : "Unable to sign", error.message, false);
    } finally {
      button.disabled = false;
      input.disabled = false;
      button.textContent = originalLabel;
      form.removeAttribute("aria-busy");
    }
  });
}

document.getElementById("refresh-registry").addEventListener("click", loadRegistry);
loadRegistry();
