// Restricted offline replay worker. No URL acquisition or direct network fallback.
import { createRequire } from "node:module";
import { readSync, writeSync, readlinkSync } from "node:fs";
import { createHash } from "node:crypto";

const require = createRequire("/runtime/package.json");
const { chromium } = require("playwright");
const ROOT = process.argv[2];
const MAX_RESOURCE_BYTES = 500000;
const MAX_RESPONSE_FRAME = 4 * Math.ceil(MAX_RESOURCE_BYTES / 3) + 4096;
const MAX_REQUEST_FRAME = 8192;
const VERSION = "159.0.8154.6";
// Match the canonical headers emitted by ReplayResponse.headers in render_broker.py.
const REPLAY_CSP = "default-src 'none'; script-src 'self' 'unsafe-inline'; " +
  "style-src 'self' 'unsafe-inline'; base-uri 'none'; form-action 'none'; " +
  "frame-src 'none'; worker-src 'none'; connect-src 'none'; object-src 'none'";
const REPLAY_MIME = Object.freeze({
  document: ["text/html; charset=utf-8"],
  script: ["application/javascript; charset=utf-8", "text/javascript; charset=utf-8"],
  stylesheet: ["text/css; charset=utf-8"],
});
// Explicit software-only rendering: the bwrap sandbox hides /dev/dri, and these
// flags keep Chromium from attempting GPU/compositor acceleration inside it.
const CPU_ONLY_LAUNCH_ARGS = Object.freeze(["--disable-gpu", "--disable-gpu-compositing"]);
let sequence = 0;
let refused = false;

function check(condition) {
  if (!condition) throw new Error("invalid replay protocol");
}
function readExact(size) {
  const data = Buffer.alloc(size);
  for (let offset = 0; offset < size;) {
    const n = readSync(0, data, offset, size - offset, null);
    check(n > 0);
    offset += n;
  }
  return data;
}
function writeAll(data) {
  for (let offset = 0; offset < data.length;) {
    const n = writeSync(1, data, offset, data.length - offset);
    check(n > 0);
    offset += n;
  }
}
function send(data) {
  const length = Buffer.alloc(4);
  length.writeUInt32BE(data.length);
  writeAll(length);
  writeAll(data);
}
function sendJson(value) {
  const data = Buffer.from(JSON.stringify(value), "utf8");
  check(data.length > 0 && data.length <= MAX_REQUEST_FRAME);
  send(data);
}
function readJson() {
  const size = readExact(4).readUInt32BE();
  check(size > 0 && size <= MAX_RESPONSE_FRAME);
  // The supervisor and ReplaySession emit compact JSON with ASCII-only
  // keys and values. Require that exact wire form before schema validation:
  // JSON.parse collapses duplicate keys; UTF-8 decoding may replace bad bytes.
  const raw = readExact(size);
  const value = JSON.parse(raw.toString("utf8"));
  check(raw.equals(Buffer.from(JSON.stringify(value), "utf8")));
  return value;
}
function exactKeys(value, keys) {
  return value !== null && typeof value === "object" &&
    !Array.isArray(value) && Object.keys(value).length === keys.length &&
    keys.every(key => Object.hasOwn(value, key));
}
function request(req, page) {
  const id = ++sequence;
  const resourceType = req.resourceType();
  check(id <= 64);
  sendJson({ version: 1, id, method: req.method(), url: req.url(),
    resource_type: resourceType, main_frame: req.frame() === page.mainFrame(),
    navigation: req.isNavigationRequest() });
  const result = readJson();
  check(exactKeys(result, ["version", "id", "reason", "response"]) &&
    result.version === 1 && result.id === id && typeof result.reason === "string");
  if (result.response === null) return null;
  check(result.reason === "approved" &&
    exactKeys(result.response, ["headers", "body_base64"]));
  const { headers, body_base64 } = result.response;
  check(exactKeys(headers, ["Content-Type", "Cache-Control", "X-Content-Type-Options",
    "Content-Security-Policy"]) && Object.values(headers).every(x => typeof x === "string") &&
    typeof body_base64 === "string");
  check(Object.hasOwn(REPLAY_MIME, resourceType) &&
    REPLAY_MIME[resourceType].includes(headers["Content-Type"]) &&
    headers["Cache-Control"] === "no-store" &&
    headers["X-Content-Type-Options"] === "nosniff" &&
    headers["Content-Security-Policy"] === REPLAY_CSP);
  const body = Buffer.from(body_base64, "base64");
  check(body.length > 0 && body.length <= MAX_RESOURCE_BYTES &&
    body.toString("base64") === body_base64);
  return { headers, body };
}

check(require("playwright/package.json").version === "1.65.1");
const browser = await chromium.launch({
  headless: true,
  chromiumSandbox: true,
  timeout: 8000,
  args: CPU_ONLY_LAUNCH_ARGS,
});
let dom;
try {
  check(browser.version() === VERSION);
  sendJson({ version: 1, kind: "ready", browser: VERSION,
    netns: readlinkSync("/proc/self/ns/net"), pidns: readlinkSync("/proc/self/ns/pid") });
  const ack = readJson();
  check(exactKeys(ack, ["version", "kind"]) && ack.version === 1 && ack.kind === "start");
  const context = await browser.newContext({ serviceWorkers: "block", acceptDownloads: false });
  try {
    await context.routeWebSocket("**/*", ws => {
      refused = true;
      ws.close({ code: 1008, reason: "blocked" });
    });
    const page = await context.newPage();
    context.on("page", popup => { refused = true; void popup.close().catch(() => {}); });
    page.on("download", download => { refused = true; void download.cancel().catch(() => {}); });
    page.on("crash", () => { refused = true; });
    page.on("frameattached", () => { refused = true; });
    page.on("framenavigated", frame => { if (frame !== page.mainFrame() || frame.url() !== ROOT) refused = true; });
    await context.route("**/*", async route => {
      try {
        const response = request(route.request(), page);
        if (!response) {
          refused = true;
          await route.abort("blockedbyclient");
        } else {
          await route.fulfill({ status: 200, ...response });
        }
      } catch {
        refused = true;
        await route.abort("blockedbyclient").catch(() => {});
      }
    });
    await page.goto(ROOT, { waitUntil: "load", timeout: 8000 });
    check(page.url() === ROOT && !refused);
    dom = Buffer.from(await page.content(), "utf8");
    check(dom.length > 0 && dom.length <= MAX_RESOURCE_BYTES && page.url() === ROOT && !refused);
  } finally { await context.close(); }
} finally { await browser.close(); }
check(!refused && dom);
sendJson({ version: 1, kind: "result", bytes: dom.length,
  sha256: createHash("sha256").update(dom).digest("hex") });
send(dom);
