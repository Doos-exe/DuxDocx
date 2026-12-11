export function element(tag, text, className) {
  const node = document.createElement(tag);
  // Filenames and server messages are untrusted text, never HTML.
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

export function formatSize(bytes) {
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
  return (bytes / (1024 * 1024)).toFixed(2) + " MB";
}

export async function requestResponse(url, { method = "GET", body } = {}) {
  try {
    return await fetch(url, {
      method, body,
      headers: method === "GET" ? undefined : { "X-DuxDocx-Request": "1" },
      credentials: "same-origin", cache: "no-store",
    });
  } catch {
    throw new Error("Cannot reach DuxDocx. Check that the local server is running and try again.");
  }
}

export async function requestJSON(url, options) {
  const response = await requestResponse(url, options);
  let data;
  try {
    data = await response.json();
  } catch {
    throw new Error("The server returned an unexpected response. Check the VS Code terminal.");
  }
  if (!response.ok) {
    throw new Error(typeof data?.detail === "string" ? data.detail : "The request could not be processed.");
  }
  return data;
}
