import { element, formatSize, requestJSON } from "./shared.js";

const status = document.getElementById("registry-status");
const table = document.getElementById("registry-table-wrap");
const body = document.getElementById("registry-body");
const refresh = document.getElementById("refresh-registry");
const empty = document.getElementById("registry-empty");
const count = document.getElementById("registry-count");
const headings = table.querySelectorAll("th");

async function deleteRecord(record, button) {
  if (!window.confirm("Delete the registry record for " + record.filename + "?\n\nThis document will no longer verify here until it is signed again. The original PDF will not be deleted.")) return;
  button.disabled = true;
  try {
    await requestJSON("/api/documents/" + encodeURIComponent(record.sha256), { method: "DELETE" });
    await loadRegistry("Registry record deleted.");
  } catch (error) {
    status.hidden = false;
    status.textContent = error.message;
    button.disabled = false;
  }
}

async function loadRegistry(message = "") {
  refresh.disabled = true;
  try {
    const { documents } = await requestJSON("/api/documents");
    body.replaceChildren();
    for (const record of documents) {
      const row = element("tr");
      const action = element("td");
      const button = element("button", "Delete", "delete-record");
      button.type = "button";
      button.setAttribute("aria-label", "Delete registry record for " + record.filename);
      button.addEventListener("click", () => deleteRecord(record, button));
      action.append(button);
      row.append(
        element("td", record.filename), element("td", record.sha256, "hash"),
        element("td", new Date(record.created_at).toLocaleString()), element("td", formatSize(record.size_bytes)), action,
      );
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
