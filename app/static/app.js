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

async function requestResponse(url, options = {}) {
  try {
    return await fetch(url, { ...options, credentials: "same-origin", cache: "no-store" });
  } catch {
    throw new Error("Cannot reach DuxDocx. Check that the local server is running and try again.");
  }
}

async function requestJSON(url, options = {}) {
  const response = await requestResponse(url, options);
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

// Keep each tool's file, preview URL and request state independent.
for (const action of ["sign", "verify", "convert"]) {
  const byId = (suffix) => document.getElementById(action + "-" + suffix);
  const form = byId("form");
  const input = byId("file");
  const result = byId("result");
  const selection = byId("selection");
  const prompt = byId("prompt");
  const preview = byId("preview");
  const frame = byId("pdf");
  const previewLink = byId("preview-link");
  const choose = byId("choose");
  const submit = byId("submit");
  const download = byId("download");
  const buttonLabel = { sign: "Sign", verify: "Verify", convert: "Convert to Word" }[action];
  let selectedFile = null;
  let previewURL = null;
  let downloadURL = null;
  let busy = false;
  let selectionVersion = 0;
  let dragDepth = 0;

  function releasePreview() {
    frame.removeAttribute("src");
    previewLink.removeAttribute("href");
    if (previewURL) URL.revokeObjectURL(previewURL);
    previewURL = null;
  }

  function releaseDownload() {
    if (downloadURL) URL.revokeObjectURL(downloadURL);
    downloadURL = null;
    if (download) {
      download.hidden = true;
      download.removeAttribute("href");
      download.removeAttribute("download");
    }
  }

  function renderResult(title, message, success, details = []) {
    prompt.hidden = true;
    preview.hidden = true;
    submit.hidden = true;
    releasePreview();
    form.classList.toggle("is-success", success);
    form.classList.toggle("is-error", !success);
    choose.textContent = "Choose another File";
    showResult(result, title, message, success, details);
  }

  async function selectFile(file, selectionError = null) {
    if (busy) return;
    const version = ++selectionVersion;
    selectedFile = null;
    releasePreview();
    releaseDownload();
    form.classList.remove("is-success", "is-error", "drag-over");
    result.hidden = true;
    preview.hidden = true;
    submit.hidden = true;
    prompt.hidden = false;
    selection.textContent = "";
    choose.textContent = "Choose a File";
    if (!file && !selectionError) return;
    let validationError = selectionError || validateFile(file);
    if (!validationError) {
      // A PDF suffix alone is not sufficient for a safe local preview.
      try {
        if (await file.slice(0, 5).text() !== "%PDF-") validationError = "This file does not contain a PDF. Choose a valid PDF document.";
      } catch {
        validationError = "This file could not be read. Please choose it again.";
      }
    }
    if (version !== selectionVersion) return;
    if (validationError) {
      renderResult("Unable to use this file", validationError, false);
      return;
    }
    selectedFile = file;
    // Normalize the MIME type for files dropped from applications that omit it.
    previewURL = URL.createObjectURL(new Blob([file], { type: "application/pdf" }));
    frame.src = previewURL + "#toolbar=0&navpanes=0&view=FitH";
    previewLink.href = previewURL;
    selection.textContent = file.name + " · " + formatSize(file.size);
    prompt.hidden = true;
    preview.hidden = false;
    submit.hidden = false;
    choose.textContent = "Change File";
  }

  choose.addEventListener("click", () => {
    input.value = "";
    input.click();
  });
  input.addEventListener("change", () => {
    if (input.files.length) selectFile(input.files[0]);
  });
  form.addEventListener("dragenter", (event) => {
    event.preventDefault();
    if (busy || !Array.from(event.dataTransfer.types).includes("Files")) return;
    dragDepth++;
    form.classList.add("drag-over");
  });
  form.addEventListener("dragover", (event) => {
    event.preventDefault();
    event.dataTransfer.dropEffect = busy ? "none" : "copy";
  });
  form.addEventListener("dragleave", (event) => {
    event.preventDefault();
    dragDepth = Math.max(0, dragDepth - 1);
    if (!dragDepth) form.classList.remove("drag-over");
  });
  form.addEventListener("drop", (event) => {
    event.preventDefault();
    dragDepth = 0;
    form.classList.remove("drag-over");
    if (busy) return;
    const files = event.dataTransfer.files;
    selectFile(files[0], files.length !== 1 ? "Please drop one PDF at a time." : null);
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (busy || !selectedFile) return;
    busy = true;
    choose.disabled = submit.disabled = input.disabled = true;
    form.setAttribute("aria-busy", "true");
    submit.textContent = { sign: "Signing…", verify: "Verifying…", convert: "Converting…" }[action];
    const body = new FormData();
    body.append("file", selectedFile);
    try {
      if (action === "convert") {
        const response = await requestResponse("/api/convert", {
          method: "POST", headers: { "X-DuxDocx-Request": "1" }, body,
        });
        if (response.status === 404) {
          throw new Error("The running server has not loaded the converter. Restart DuxDocx, refresh this page, and choose your PDF again.");
        }
        if (!response.ok) {
          const data = await response.json().catch(() => ({}));
          throw new Error(typeof data.detail === "string" ? data.detail : "The PDF could not be converted. Please try again.");
        }
        if (response.headers.get("content-type")?.split(";", 1)[0] !== "application/vnd.openxmlformats-officedocument.wordprocessingml.document") {
          throw new Error("The converter returned an unexpected file. Please try again.");
        }
        const blob = await response.blob();
        if (!blob.size) throw new Error("The converter returned an empty file. Please try again.");
        const warnings = JSON.parse(response.headers.get("X-DuxDocx-Warnings") || "[]");
        renderResult("Word file ready", "Download your document, then review its text and formatting in Word.", true,
          [["Source pages", response.headers.get("X-DuxDocx-Pages") || "—"]]);
        if (warnings.length) {
          const notes = element("ul", undefined, "conversion-warnings");
          for (const warning of warnings) notes.append(element("li", warning));
          result.append(notes);
        }
        downloadURL = URL.createObjectURL(blob);
        download.href = downloadURL;
        const encodedName = response.headers.get("content-disposition")?.match(/filename\*=UTF-8''([^;]+)/i);
        download.download = encodedName ? decodeURIComponent(encodedName[1]) : "converted.docx";
        download.hidden = false;
        return;
      }
      const data = await requestJSON("/api/" + action, {
        method: "POST",
        headers: { "X-DuxDocx-Request": "1" },
        body,
      });
      if (action === "sign") {
        const record = data.document;
        renderResult(
          data.already_registered ? "Already registered" : "Document signed",
          data.already_registered
            ? "These exact file contents already have a record. The original record was kept."
            : "The signature and fingerprint are saved in your local registry.",
          true,
          [
            ["Registered file", record.filename],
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
          details.push(["Registered file", data.document.filename]);
          details.push(["Registered", formatDate(data.document.created_at)]);
        }
        renderResult(data.verified ? "Verified" : "Verification Failed", data.reason, data.verified, details);
      }
    } catch (error) {
      releaseDownload();
      renderResult("Unable to " + action, error.message, false);
    } finally {
      busy = false;
      choose.disabled = submit.disabled = input.disabled = false;
      submit.textContent = buttonLabel;
      form.removeAttribute("aria-busy");
      // The submit control is replaced by the result; keep keyboard focus in the tool.
      if (document.activeElement === submit || document.activeElement === document.body) {
        (download && !download.hidden ? download : choose).focus({ preventScroll: true });
      }
    }
  });
  window.addEventListener("pagehide", (event) => {
    // Preserve object URLs when the browser stores this page in its back/forward cache.
    if (!event.persisted) {
      releasePreview();
      releaseDownload();
    }
  });
}

// Prevent dropping a file outside a tool from navigating away from the workspace.
for (const eventName of ["dragover", "drop"]) {
  window.addEventListener(eventName, (event) => {
    if (Array.from(event.dataTransfer.types).includes("Files")) event.preventDefault();
  });
}

function setupNavigation() {
  const hero = document.querySelector(".hero-brand");
  const header = document.querySelector(".header-brand");
  const about = document.getElementById("about");
  const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const floating = element("div", undefined, "brand flying-brand");
  floating.setAttribute("aria-hidden", "true");
  for (const child of hero.children) floating.append(child.cloneNode(true));
  floating.hidden = true;
  document.body.append(floating);
  const links = [...document.querySelectorAll("[data-nav]")];
  const sections = links.map((link) => document.getElementById(link.dataset.nav));
  let geometry;
  let scheduled = false;

  function measure() {
    const start = hero.getBoundingClientRect();
    const end = header.getBoundingClientRect();
    const headerHeight = document.querySelector(".site-header").offsetHeight;
    geometry = {
      startX: start.left, startY: start.top + window.scrollY,
      endX: end.left, endY: end.top,
      startSize: parseFloat(getComputedStyle(hero).fontSize),
      endSize: parseFloat(getComputedStyle(header).fontSize),
      // Finish the handoff early so the header is settled as About arrives.
      distance: Math.min(420, Math.max(220, (about.offsetTop - headerHeight) * .55)),
      headerHeight,
    };
    update();
  }
  function update() {
    scheduled = false;
    if (!geometry) return;
    const scrollY = Math.max(0, window.scrollY);
    const progress = Math.min(1, scrollY / geometry.distance);
    const animate = !motion.matches;
    const inFlight = animate && progress > 0 && progress < 1;
    document.body.classList.toggle("logo-at-home", animate && progress === 0);
    document.body.classList.toggle("logo-in-flight", inFlight);
    document.body.classList.toggle("logo-docked", animate && progress === 1);
    floating.hidden = !inFlight;
    if (inFlight) {
      const ease = 1 - Math.pow(1 - progress, 3);
      const x = geometry.startX + (geometry.endX - geometry.startX) * ease;
      const startY = geometry.startY - scrollY;
      const y = startY + (geometry.endY - startY) * ease;
      const size = geometry.startSize + (geometry.endSize - geometry.startSize) * ease;
      // Render the SVG and glyphs at their displayed size. Scaling a small
      // compositor layer up to hero size made the original landing title blur.
      floating.style.fontSize = size + "px";
      floating.style.transform = "translate(" + x + "px," + y + "px)";
    }
    let active = null;
    for (const section of [...sections].sort((a, b) => a.offsetTop - b.offsetTop)) {
      if (section.getBoundingClientRect().top <= geometry.headerHeight + 80) active = section.id;
    }
    for (const link of links) {
      if (link.dataset.nav === active) link.setAttribute("aria-current", "location");
      else link.removeAttribute("aria-current");
    }
  }
  window.addEventListener("scroll", () => {
    if (!scheduled) {
      scheduled = true;
      requestAnimationFrame(update);
    }
  }, { passive: true });
  window.addEventListener("resize", measure);
  window.addEventListener("pageshow", measure);
  motion.addEventListener("change", measure);
  new ResizeObserver(measure).observe(document.querySelector("main"));
  document.fonts.ready.then(measure);
  measure();

  const revealTargets = [...about.querySelectorAll(".section-kicker, .about-copy, .how-card")];
  let revealObserver;
  function revealAbout() {
    revealObserver?.disconnect();
    if (motion.matches || !("IntersectionObserver" in window)) {
      for (const target of revealTargets) target.classList.add("is-revealed");
      return;
    }
    revealObserver = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting) {
          entry.target.classList.add("is-revealed");
          revealObserver.unobserve(entry.target);
        }
      }
    }, { threshold: .12, rootMargin: "0px 0px -24px 0px" });
    for (const target of revealTargets) {
      target.classList.add("scroll-reveal");
      if (!target.classList.contains("is-revealed")) revealObserver.observe(target);
    }
  }
  // Keyboard navigation must never land on an unrevealed control.
  about.addEventListener("focusin", (event) => {
    event.target.closest(".scroll-reveal")?.classList.add("is-revealed");
  });
  motion.addEventListener("change", revealAbout);
  revealAbout();

  const toggleDemo = document.getElementById("toggle-demo");
  toggleDemo.addEventListener("click", () => {
    const paused = document.body.classList.toggle("demo-paused");
    toggleDemo.setAttribute("aria-pressed", String(paused));
    toggleDemo.setAttribute("aria-label", paused ? "Play walkthrough" : "Pause walkthrough");
    toggleDemo.firstElementChild.textContent = paused ? "▷" : "Ⅱ";
  });
  function updateMotionControl() {
    toggleDemo.hidden = motion.matches;
  }
  motion.addEventListener("change", updateMotionControl);
  updateMotionControl();
}

setupNavigation();
document.getElementById("refresh-registry").addEventListener("click", loadRegistry);
loadRegistry();
