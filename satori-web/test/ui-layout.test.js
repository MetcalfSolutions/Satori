import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PUBLIC_DIR = path.resolve(__dirname, "..", "public");

const styleCss = fs.readFileSync(path.join(PUBLIC_DIR, "style.css"), "utf8");
const indexHtml = fs.readFileSync(path.join(PUBLIC_DIR, "index.html"), "utf8");
const appJs = fs.readFileSync(path.join(PUBLIC_DIR, "app.js"), "utf8");

test("memory drawer carries fixed positioning and hidden-by-default rules", () => {
  const closedBlockMatch = styleCss.match(/#memory-drawer\.drawer\s*\{([^}]*)\}/);
  assert.ok(closedBlockMatch, "Expected #memory-drawer.drawer rule in style.css");
  const closedBlock = closedBlockMatch[1];

  assert.match(closedBlock, /position:\s*fixed;/);
  assert.match(closedBlock, /top:\s*0;/);
  assert.match(closedBlock, /bottom:\s*0;/);
  assert.match(closedBlock, /right:\s*0;/);
  assert.match(closedBlock, /z-index:\s*40;/);
  assert.match(closedBlock, /visibility:\s*hidden;/);
  assert.match(closedBlock, /transform:\s*translateX\(100%\);/);

  const openBlockMatch = styleCss.match(/#app\.memory-open\s+#memory-drawer\.drawer\s*\{([^}]*)\}/);
  assert.ok(openBlockMatch, "Expected #app.memory-open #memory-drawer.drawer rule in style.css");
  const openBlock = openBlockMatch[1];

  assert.match(openBlock, /transform:\s*translateX\(0\);/);
  assert.match(openBlock, /visibility:\s*visible;/);
});

test("memory drawer HTML includes accessibility attributes and host-access privacy notice", () => {
  const drawerMatch = indexHtml.match(/<aside[^>]*id="memory-drawer"[^>]*>([\s\S]*?)<\/aside>/);
  assert.ok(drawerMatch, "Expected #memory-drawer <aside> in index.html");
  const drawerTag = indexHtml.match(/<aside[^>]*id="memory-drawer"[^>]*>/)?.[0] ?? "";

  assert.match(drawerTag, /aria-hidden="true"/);
  assert.match(drawerTag, /\binert\b/);

  const privacyNoteMatch = drawerMatch[1].match(/<p[^>]*id="memory-privacy-note"[^>]*>([\s\S]*?)<\/p>/);
  assert.ok(privacyNoteMatch, "Expected #memory-privacy-note inside #memory-drawer");
  assert.match(privacyNoteMatch[1], /host administrator/i);
});

async function loadAppSandbox(fetchImpl) {
  const createdElements = [];
  const makeStubEl = () => {
    let text = "";
    const textHistory = [];
    const el = {
      className: "",
      value: "",
      scrollTop: 0,
      scrollHeight: 0,
      style: {},
      classList: {
        add() {},
        remove() {},
        toggle() {},
        contains() {
          return false;
        },
      },
      addEventListener() {},
      setAttribute() {},
      removeAttribute() {},
      remove() {},
      append() {},
      replaceChildren() {},
      querySelector() {
        return null;
      },
      focus() {},
      get textContent() {
        return text;
      },
      set textContent(next) {
        text = String(next);
        textHistory.push(text);
      },
      textHistory,
    };
    return el;
  };

  const elementsById = new Map();
  const context = {
    console,
    TextDecoder,
    TextEncoder,
    AbortController,
    URLSearchParams,
    document: {
      getElementById(id) {
        if (!elementsById.has(id)) elementsById.set(id, makeStubEl());
        return elementsById.get(id);
      },
      createElement() {
        const el = makeStubEl();
        createdElements.push(el);
        return el;
      },
      addEventListener() {},
    },
    window: {
      addEventListener() {},
    },
    fetch:
      fetchImpl ??
      (async (url) => {
        if (url === "/api/auth/config") {
          return { ok: true, json: async () => ({ inviteRequired: false }) };
        }
        return { ok: false, status: 401, json: async () => ({}) };
      }),
  };

  vm.runInNewContext(appJs, context, { filename: "app.js" });
  await new Promise((resolve) => setTimeout(resolve, 0));
  return { context, createdElements };
}

function sseResponseFromChunks(chunks) {
  const encoder = new TextEncoder();
  const stream = new ReadableStream({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(encoder.encode(chunk));
      }
      controller.close();
    },
  });
  return { ok: true, body: stream };
}

test("readSse parses CRLF, CR, and LF delimiters, ignores comment frames, and joins multi-line data", async () => {
  const { context } = await loadAppSandbox();
  const events = [];
  const res = sseResponseFromChunks([
    ": keepalive comment\r\n\r\n",
    "event: delta\r",
    '\ndata: {"text":"split-crlf"}\r\n\r\n',
    ": inline comment\revent: reset\rdata: {}\r\r",
    'event: message\ndata: {"text":\ndata: "multi-line"}\n\n',
    'data: {"status":"default-event"}\n\n',
  ]);

  await context.readSse(res, (event, data) => {
    events.push({ event, data });
  });

  assert.deepEqual(JSON.parse(JSON.stringify(events)), [
    { event: "delta", data: { text: "split-crlf" } },
    { event: "reset", data: {} },
    { event: "message", data: { text: "multi-line" } },
    { event: "message", data: { status: "default-event" } },
  ]);
});

test("send clears the streaming bubble on event: reset before reconciling on message", async () => {
  const fetchImpl = async (url) => {
    if (url === "/api/auth/config") {
      return { ok: true, json: async () => ({ inviteRequired: false }) };
    }
    if (url === "/api/auth/session") {
      return { ok: false, status: 401, json: async () => ({}) };
    }
    if (url === "/api/conversations") {
      return { ok: true, json: async () => ({ id: 42 }) };
    }
    if (url === "/api/conversations/42/submit") {
      return sseResponseFromChunks([
        'event: delta\ndata: {"text":"pre-tool draft"}\n\n',
        "event: reset\ndata: {}\n\n",
        'event: delta\ndata: {"text":"clean retry"}\n\n',
        'event: message\ndata: {"text":"clean retry"}\n\n',
        'event: done\ndata: {"status":"done"}\n\n',
      ]);
    }
    throw new Error(`Unexpected fetch: ${url}`);
  };

  const { context, createdElements } = await loadAppSandbox(fetchImpl);
  await context.send("Check reference");

  const assistantBubble = createdElements.find((el) => el.className.includes("assistant"));
  assert.ok(assistantBubble, "Expected an assistant streaming bubble");
  assert.deepEqual(assistantBubble.textHistory, [
    "",
    "pre-tool draft",
    "",
    "clean retry",
    "clean retry",
  ]);
  assert.equal(assistantBubble.textContent, "clean retry");
});
