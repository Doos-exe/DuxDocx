// Optional Windows browser smoke test: node tests/browser_converter.mjs
// Uses installed Chrome and Node 22+, with disposable server data and files.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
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
from test_converter import make_document, FORMATTED_PAGE
from app.main import create_app
scratch = Path(sys.argv[1])
(scratch / 'sample.pdf').write_bytes(make_document([FORMATTED_PAGE, FORMATTED_PAGE]))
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
async function upload(name) {
  const { root: document } = await cdp("DOM.getDocument");
  const { nodeId } = await cdp("DOM.querySelector", { nodeId: document.nodeId, selector: "#convert-file" });
  await cdp("DOM.setFileInputFiles", { nodeId, files: [path.join(scratch, name)] });
  await until(() => evaluate("!document.getElementById('convert-submit').hidden"), "Upload preview did not appear.");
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
  await cdp("Browser.setDownloadBehavior", { behavior: "allow", downloadPath: scratch });
  await cdp("Emulation.setDeviceMetricsOverride", { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
  await cdp("Page.navigate", { url: `http://127.0.0.1:${port}/#docx` });
  await until(() => evaluate("document.readyState === 'complete' && !!document.getElementById('convert-form')"), "Page failed to load.");
  await upload("sample.pdf");
  assert.equal(await evaluate("document.querySelector('#convert-result h3').textContent"), "Word file ready");
  await evaluate("document.getElementById('convert-download').click()");
  await until(() => fs.existsSync(path.join(scratch, "sample.docx")), "DOCX download failed.");
  assert.equal(fs.readFileSync(path.join(scratch, "sample.docx")).subarray(0, 2).toString(), "PK");
  console.log("PASS: select PDF, convert two pages, download DOCX.");
  await upload("scanned.pdf");
  assert.match(await evaluate("document.getElementById('convert-result').textContent"), /OCR/);
  assert.equal(await evaluate("document.getElementById('convert-download').hidden"), true);
  console.log("PASS: scanned PDF explains OCR and clears the previous download.");
  await cdp("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 1, mobile: true });
  await upload("sample.pdf");
  assert.equal(await evaluate("document.querySelector('#convert-result h3').textContent"), "Word file ready");
  assert.ok(await evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "Page overflows the mobile viewport.");
  await evaluate("document.getElementById('docx').scrollIntoView(); document.querySelector('.how-card').classList.add('demo-paused')");
  await delay(500);
  const screenshot = await cdp("Page.captureScreenshot", { format: "png" });
  fs.writeFileSync(path.join(scratch, "mobile.png"), Buffer.from(screenshot.data, "base64"));
  assert.equal(browserErrors.length, 0, JSON.stringify(browserErrors));
  console.log("PASS: mobile layout, retry after an error, no browser exceptions.");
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
