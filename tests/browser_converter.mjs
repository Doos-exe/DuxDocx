// Optional Windows browser smoke test: node tests/browser_converter.mjs
// Uses installed Chrome and Node 22+, with disposable server data and files.
import assert from "node:assert/strict";
import { execFileSync, spawn } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "duxdocx-browser-"));
const chromePath = path.join(process.env.ProgramFiles || "C:\\Program Files", "Google/Chrome/Application/chrome.exe");
assert.ok(fs.existsSync(chromePath), "Install Chrome before running this optional check.");
const listener = net.createServer();
await new Promise((resolve) => listener.listen(0, "127.0.0.1", resolve));
const port = listener.address().port;
await new Promise((resolve) => listener.close(resolve));
const serverCode = `
from pathlib import Path
import sys
import uvicorn
sys.path.insert(0, 'tests')
from test_converter import make_document, FORMATTED_PAGE, pictured_table_pdf, merged_schedule_pdf
from app.main import create_app
scratch = Path(sys.argv[1])
(scratch / 'sample.pdf').write_bytes(make_document([FORMATTED_PAGE, FORMATTED_PAGE]))
(scratch / 'table-scan.pdf').write_bytes(pictured_table_pdf())
(scratch / 'merged-schedule.pdf').write_bytes(merged_schedule_pdf())
(scratch / 'scanned.pdf').write_bytes(make_document([''], image=True))
uvicorn.run(create_app(scratch / 'data'), host='127.0.0.1', port=int(sys.argv[2]), log_level='error')
`;
const server = spawn(path.join(root, ".venv/Scripts/python.exe"), ["-B", "-c", serverCode, scratch, String(port)], { cwd: root, windowsHide: true, stdio: ["ignore", "ignore", "pipe"] });
let serverErrors = "";
server.stderr.on("data", (chunk) => { serverErrors += chunk; });
let chrome, socket;
let id = 0;
const pending = new Map();
const browserErrors = [];
const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
async function until(check, message) {
  const deadline = Date.now() + 20000;
  while (Date.now() < deadline) {
    if (await check()) return;
    await delay(150);
  }
  throw new Error(message + "\n" + serverErrors);
}
function cdp(method, params = {}) {
  const requestId = ++id;
  return new Promise((resolve, reject) => {
    const timeout = setTimeout(() => { pending.delete(requestId); reject(new Error("Timed out: " + method)); }, 10000);
    pending.set(requestId, { resolve, reject, timeout });
    socket.send(JSON.stringify({ id: requestId, method, params }));
  });
}
async function evaluate(expression) {
  const result = await cdp("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
  if (result.exceptionDetails) throw new Error(JSON.stringify(result.exceptionDetails));
  return result.result.value;
}
async function selectPdf(action, name) {
  const { result } = await cdp("Runtime.evaluate", { expression: `document.getElementById('${action}-file')` });
  assert.ok(result.objectId, "Missing file input for " + action);
  await cdp("DOM.setFileInputFiles", { objectId: result.objectId, files: [path.join(scratch, name)] });
  await until(() => evaluate(`!document.getElementById('${action}-submit').hidden`), "Upload preview did not appear.");
}
async function checkRefresh(action) {
  const cleared = await evaluate(`(() => {
    const field = (suffix) => document.getElementById('${action}-' + suffix);
    field("refresh").click();
    return field("file").files.length === 0 && !field("prompt").hidden &&
      field("preview").hidden && !field("pdf")?.hasAttribute("src") && !field("preview-link").hasAttribute("href") &&
      field("submit").hidden && field("result").hidden && !field("selection").textContent &&
      field("refresh").disabled && document.activeElement === field("choose");
  })()`);
  assert.ok(cleared, "Refresh failed for " + action);
}
async function upload(name) {
  await selectPdf("convert", name);
  assert.equal(await evaluate("document.querySelector('#convert-form iframe')"), null);
  assert.ok(await evaluate("document.getElementById('convert-preview-link').hasAttribute('href')"));
  await evaluate("document.getElementById('convert-submit').click()");
  await until(() => evaluate("!document.getElementById('convert-form').hasAttribute('aria-busy')"), "Conversion did not complete.");
}
try {
  await until(async () => { try { return (await fetch(`http://127.0.0.1:${port}/`)).ok; } catch { return false; } }, "Test server failed to start.");
  chrome = spawn(chromePath, ["--headless=new", "--remote-debugging-port=0", "--no-first-run", "--no-default-browser-check", `--user-data-dir=${path.join(scratch, "chrome")}`, "about:blank"], { windowsHide: true, stdio: "ignore" });
  const activePort = path.join(scratch, "chrome/DevToolsActivePort");
  await until(() => fs.existsSync(activePort), "Chrome failed to start.");
  const debugPort = fs.readFileSync(activePort, "utf8").split("\n")[0];
  const targets = await (await fetch(`http://127.0.0.1:${debugPort}/json/list`)).json();
  socket = new WebSocket(targets.find((target) => target.type === "page").webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { socket.addEventListener("open", resolve); socket.addEventListener("error", reject); });
  socket.addEventListener("message", ({ data }) => {
    const message = JSON.parse(data);
    if (message.method === "Runtime.exceptionThrown") browserErrors.push(message.params);
    const request = pending.get(message.id);
    if (!request) return;
    clearTimeout(request.timeout);
    pending.delete(message.id);
    if (message.error) request.reject(new Error(JSON.stringify(message.error)));
    else request.resolve(message.result);
  });
  await cdp("Runtime.enable");
  await cdp("Page.enable");
  // Exercise geometry from an independent PDF exporter as well as our fixtures.
  const { frameTree } = await cdp("Page.getFrameTree");
  await cdp("Page.setDocumentContent", {
    frameId: frameTree.frame.id,
    html: `<!doctype html><style>table { border-collapse: collapse } td, th { border: 1px solid; padding: 6px 16px }</style>
      <table><tr><th>Course</th><th>Room</th></tr><tr><td>History</td><td>204</td></tr>
      <tr><td>Biology</td><td></td></tr></table>`,
  });
  const printed = await cdp("Page.printToPDF", { printBackground: true });
  fs.writeFileSync(path.join(scratch, "schedule.pdf"), Buffer.from(printed.data, "base64"));
  await cdp("Browser.setDownloadBehavior", { behavior: "allow", downloadPath: scratch });
  await cdp("Emulation.setDeviceMetricsOverride", { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
  await cdp("Page.navigate", { url: `http://127.0.0.1:${port}/#docx` });
  await until(() => evaluate("location.pathname === '/pdf-to-word' && document.readyState === 'complete' && !!document.getElementById('convert-form')"), "Page failed to load.");
  await upload("sample.pdf");
  assert.equal(await evaluate("document.querySelector('#convert-result h3').textContent"), "Word file ready");
  await evaluate("document.getElementById('convert-download').click()");
  await until(() => fs.existsSync(path.join(scratch, "sample.docx")), "DOCX download failed.");
  assert.equal(fs.readFileSync(path.join(scratch, "sample.docx")).subarray(0, 2).toString(), "PK");
  console.log("PASS: select PDF, convert two pages, download DOCX.");
  await checkRefresh("convert");
  assert.equal(await evaluate("document.getElementById('convert-download').hasAttribute('href')"), false);
  await upload("scanned.pdf");
  assert.match(await evaluate("document.getElementById('convert-result').textContent"), /OCR/);
  assert.equal(await evaluate("document.getElementById('convert-download').hidden"), false);
  console.log("PASS: scanned PDF is downloadable with an OCR note.");
  await cdp("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 1, mobile: true });
  await upload("sample.pdf");
  assert.equal(await evaluate("document.querySelector('#convert-result h3').textContent"), "Word file ready");
  assert.ok(await evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "Page overflows the mobile viewport.");
  await delay(500);
  const screenshot = await cdp("Page.captureScreenshot", { format: "png" });
  fs.writeFileSync(path.join(scratch, "mobile.png"), Buffer.from(screenshot.data, "base64"));
  await cdp("Emulation.setDeviceMetricsOverride", { width: 320, height: 740, deviceScaleFactor: 1, mobile: true });
  assert.ok(await evaluate("document.querySelector('nav').getBoundingClientRect().right <= innerWidth"), "Phone navigation is clipped.");

  await cdp("Emulation.setDeviceMetricsOverride", { width: 1600, height: 1400, deviceScaleFactor: 1, mobile: false });
  await cdp("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: "reduce" }] });
  await cdp("Page.navigate", { url: `http://127.0.0.1:${port}/` });
  await until(() => evaluate("!location.hash && !!document.querySelector('.flying-brand')"), "Landing page did not load.");
  await evaluate("document.querySelector('nav [data-nav=sign]').click()");
  await until(() => evaluate("location.hash === '#sign' && document.querySelector('nav [data-nav=sign]').getAttribute('aria-current') === 'location'"), "Signing link was not active.");
  await selectPdf("sign", "sample.pdf");
  await selectPdf("verify", "sample.pdf");
  await checkRefresh("sign");
  assert.equal(await evaluate("document.getElementById('verify-preview').hidden"), false);
  await checkRefresh("verify");
  await evaluate("document.querySelector('nav a[href=\"/pdf-to-word\"]').click()");
  await until(() => evaluate("location.pathname === '/pdf-to-word' && document.readyState === 'complete' && !!document.getElementById('convert-form')"), "Converter link failed.");
  const inspectCells = `
import json, sys, zipfile
from xml.etree import ElementTree as ET
with zipfile.ZipFile(sys.argv[1]) as archive:
    document = ET.fromstring(archive.read("word/document.xml"))
ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
assert document.find(".//w:framePr", ns) is None
assert document.find(".//w:txbxContent", ns) is None
assert document.find(".//w:tblpPr", ns) is None
assert document.find(".//{*}anchor") is None
rows = [["".join(cell.itertext()) for cell in row.findall("w:tc", ns)] for row in document.findall(".//w:tbl/w:tr", ns)]
print(json.dumps(rows))
`;
  const simpleRows = [["Course", "Room"], ["History", "204"], ["Biology", ""]];
  const mergedRows = [["Group", "Week one"], ["Sciences", "Biology", "214"],
    ["", "Physics", "312"], ["Arts", "History", "204"]];
  for (const [name, expected] of [["schedule", simpleRows], ["table-scan", simpleRows], ["merged-schedule", mergedRows]]) {
    await upload(name + ".pdf");
    await evaluate("document.getElementById('convert-download').click()");
    const downloaded = path.join(scratch, name + ".docx");
    await until(() => fs.existsSync(downloaded), name + " did not download.");
    const rows = execFileSync(path.join(root, ".venv/Scripts/python.exe"), ["-B", "-c", inspectCells, downloaded],
      { encoding: "utf8", windowsHide: true });
    assert.deepEqual(JSON.parse(rows), expected);
  }
  console.log("PASS: digital, scanned, and merged tables download with correct cells and no floating images.");
  await evaluate("document.querySelector('nav a[href=\"/#sign\"]').click()");
  await until(() => evaluate("location.pathname === '/' && location.hash === '#sign' && document.readyState === 'complete' && !!document.getElementById('sign-form')"), "Return to signing failed.");
  for (const [action, title] of [["sign", "Document signed"], ["verify", "Verified"]]) {
    await selectPdf(action, "sample.pdf");
    await evaluate(`document.getElementById('${action}-submit').click()`);
    await until(() => evaluate(`document.querySelector('#${action}-result h3')?.textContent === '${title}'`),
      "Missing result after " + action);
  }
  await cdp("Page.navigate", { url: `http://127.0.0.1:${port}/database` });
  await until(() => evaluate("document.querySelector('#registry-body td')?.textContent === 'sample.pdf'"),
    "Signed PDF missing from the registry.");
  await evaluate("window.confirm = () => false; document.querySelector('.delete-record').click()");
  assert.equal(await evaluate("document.querySelector('.delete-record').disabled"), false);
  await evaluate("window.confirm = () => true; document.querySelector('.delete-record').click()");
  await until(() => evaluate("document.getElementById('registry-status').textContent === 'Registry record deleted.'"),
    "Confirmed deletion did not update the registry.");
  assert.equal(await evaluate("document.getElementById('registry-empty').hidden"), false);
  console.log("PASS: sign, verify, list the signed PDF, cancel and confirm registry deletion.");
  assert.equal(browserErrors.length, 0, JSON.stringify(browserErrors));
  console.log("PASS: phone header, tall-screen section navigation, retry after an error, no browser exceptions.");
  console.log("Generated test artifacts: " + scratch);
} finally {
  if (socket?.readyState === WebSocket.OPEN) {
    await cdp("Browser.close").catch(() => {});
    socket.close();
  }
  for (const request of pending.values()) clearTimeout(request.timeout);
  chrome?.kill();
  server.kill();
}
