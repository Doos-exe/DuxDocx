"use strict";

const status = document.getElementById("registry-status");
const table = document.getElementById("registry-table-wrap");
const body = document.getElementById("registry-body");
const refresh = document.getElementById("refresh-registry");
const empty = document.getElementById("registry-empty");
const count = document.getElementById("registry-count");
const headings = table.querySelectorAll("th");

function cell(text, className) {
  const td = document.createElement("td");
  td.textContent = text;
  if (className) td.className = className;
  return td;
}
function formatSize(bytes) {
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
  return (bytes / (1024 * 1024)).toFixed(2) + " MB";
}
async function request(url, options = {}) {
  let response;
  try {
    response = await fetch(url, { ...options, credentials: "same-origin", cache: "no-store" });
  } catch {
    throw new Error("Cannot reach DuxDocx. Check that the local server is running.");
  }
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || "The request could not be processed.");
  return data;
}
async function loadRegistry(message = "") {
  refresh.disabled = true;
  try {
    const { documents } = await request("/api/documents");
    body.replaceChildren();
    for (const record of documents) {
      const row = document.createElement("tr");
      const action = document.createElement("td");
      const button = document.createElement("button");
      button.type = "button";
      button.className = "delete-record";
      button.textContent = "Delete";
      button.setAttribute("aria-label", "Delete registry record for " + record.filename);
      button.addEventListener("click", async () => {
        if (!window.confirm("Delete the registry record for " + record.filename + "?\n\nThis document will no longer verify here until it is signed again. The original PDF will not be deleted.")) return;
        button.disabled = true;
        try {
          await request("/api/documents/" + encodeURIComponent(record.sha256), {
            method: "DELETE", headers: { "X-DuxDocx-Request": "1" },
          });
          await loadRegistry("Registry record deleted.");
        } catch (error) {
          status.hidden = false;
          status.textContent = error.message;
          button.disabled = false;
        }
      });
      action.append(button);
      row.append(cell(record.filename), cell(record.sha256, "hash"),
        cell(new Date(record.created_at).toLocaleString()), cell(formatSize(record.size_bytes)), action);
      // Compact rows use the same field labels as the table header.
      for (let column = 1; column < row.cells.length - 1; column++) {
        row.cells[column].dataset.label = headings[column].textContent;
      }
      body.append(row);
    }
    table.hidden = documents.length === 0;
    empty.hidden = documents.length !== 0;
    count.textContent = "(" + documents.length + ")";
    status.hidden = !message;
    status.textContent = message;
  } catch (error) {
    table.hidden = true;
    empty.hidden = true;
    count.textContent = "";
    status.hidden = false;
    status.textContent = error.message;
  } finally {
    refresh.disabled = false;
  }
}
refresh.addEventListener("click", () => loadRegistry());
loadRegistry();
