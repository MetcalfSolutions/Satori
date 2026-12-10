import fs from "node:fs";
import path from "node:path";

import { BACKGROUND_CONTEXT } from "@earendil-works/chord/context";

import { HOST_MEMORY_INSTRUCTIONS, userVaultDir } from "./vault.js";

/**
 * Appended to resumed instructions only when `index.db` is newer than the
 * mtime stored for that conversation. It is not written into the person's
 * message, and it is replaced on the next resume.
 */
const VAULT_FRESHNESS_CUE = `

---

## Vault freshness

The memory vault has changed since this conversation's previous turn. Before answering, call vault_status so signals written in other conversations are visible. Do not announce this check, and do not treat this note as something the person said.
`;

/**
 * Durable conversation history.
 *
 * A bare read walks every committed entry, oldest first, in pages of 100,
 * and stops at {@link FULL_HISTORY_LIMIT}. That keeps early turns that the
 * previous single 100-entry fetch dropped, and the response stays a JSON
 * array. `?limit=` or `?cursor=` opts into one page, `{ items, nextCursor }`,
 * in the same oldest-first order.
 */

/** Safety ceiling for a bare `/entries` or `/log` read, and the largest page. */
const FULL_HISTORY_LIMIT = 2000;

const HISTORY_PAGE = 100;
const DEFAULT_PAGE_LIMIT = 100;

/**
 * Reads `limit` and `cursor` from a history URL.
 * Neither parameter means the backwards-compatible full array.
 * Either parameter means one page.
 *
 * @param {URLSearchParams} searchParams
 * @returns {{ error: string } | { paginated: false } | { paginated: true, limit: number, cursor: object | undefined }}
 */
function parseHistoryQuery(searchParams) {
  const paginated = searchParams.has("limit") || searchParams.has("cursor");
  if (!paginated) return { paginated: false };

  let limit = DEFAULT_PAGE_LIMIT;
  if (searchParams.has("limit")) {
    const raw = searchParams.get("limit") ?? "";
    if (!/^\d+$/.test(raw)) {
      return { error: "limit must be an integer from 1 to 2000" };
    }
    limit = Number(raw);
    if (limit < 1 || limit > FULL_HISTORY_LIMIT) {
      return { error: "limit must be an integer from 1 to 2000" };
    }
  }

  let cursor;
  const rawCursor = searchParams.get("cursor");
  if (rawCursor) {
    try {
      cursor = JSON.parse(rawCursor);
    } catch {
      return { error: "cursor is invalid" };
    }
    if (cursor === null || typeof cursor !== "object" || Array.isArray(cursor)) {
      return { error: "cursor is invalid" };
    }
  }
  return { paginated: true, limit, cursor };
}

/**
 * Oldest-first durable entries for one conversation, walking cursors until
 * the history is exhausted or {@link FULL_HISTORY_LIMIT} is reached.
 *
 * @param {object} conv
 * @returns {Promise<object[]>}
 */
async function readFullHistory(conv) {
  const items = [];
  let cursor;
  while (items.length < FULL_HISTORY_LIMIT) {
    const page = await conv.entries(
      { order: "ascending" },
      Math.min(HISTORY_PAGE, FULL_HISTORY_LIMIT - items.length),
      cursor,
      BACKGROUND_CONTEXT,
    );
    const batch = page.items ?? [];
    items.push(...batch);
    if (page.next === undefined || batch.length === 0) break;
    cursor = page.next;
  }
  return items.slice(0, FULL_HISTORY_LIMIT);
}

/** One ascending page. A malformed cursor is reported as `{ error }` rather than thrown. */
async function readEntryPage(conv, limit, cursor) {
  try {
    const page = await conv.entries({ order: "ascending" }, limit, cursor, BACKGROUND_CONTEXT);
    return { items: [...(page.items ?? [])], nextCursor: page.next ?? null };
  } catch (err) {
    if (err?.name === "StorageRequestError" || /cursor/i.test(err?.message ?? "")) {
      return { error: "cursor is invalid" };
    }
    throw err;
  }
}

/**
 * The HTTP body for `/entries` or `/log`. `present` maps one durable record
 * to the client or host shape.
 *
 * @returns {Promise<{ status: number, body: object | object[] }>}
 */
async function presentHistory(conv, searchParams, present) {
  const query = parseHistoryQuery(searchParams);
  if (query.error) return { status: 400, body: { error: query.error } };
  if (!query.paginated) {
    const items = await readFullHistory(conv);
    return { status: 200, body: items.map(present) };
  }
  const page = await readEntryPage(conv, query.limit, query.cursor);
  if (page.error) return { status: 400, body: { error: page.error } };
  return {
    status: 200,
    body: { items: page.items.map(present), nextCursor: page.nextCursor },
  };
}

/** Sidebar title taken from the first user message: at most 60 characters. */
function autoTitleFrom(text) {
  if (typeof text !== "string" || text.length === 0) return null;
  if (text.length <= 60) return text;
  return `${text.slice(0, 60).trimEnd()}…`;
}

/** Text of the earliest user entry, or "" when the conversation has none yet. */
async function firstUserText(conv) {
  let cursor;
  while (true) {
    const page = await conv.entries({ order: "ascending" }, HISTORY_PAGE, cursor, BACKGROUND_CONTEXT);
    const found = (page.items ?? []).find((record) => record.kind === "pi.user");
    if (found) return entryText(found);
    if (page.next === undefined || (page.items ?? []).length === 0) return "";
    cursor = page.next;
  }
}

/**
 * Stores `auto_title` once, from the first user entry. Later submits and
 * the conversation list do not scan history again. A custom title is left
 * untouched; the list prefers it.
 */
async function rememberAutoTitle(auth, conv, conversationId, userId) {
  const row = auth.conversationRow(conversationId);
  if (!row || row.title || row.autoTitle) return;
  const title = autoTitleFrom(await firstUserText(conv));
  if (title) auth.setAutoTitle(conversationId, userId, title);
}

/** `index.db` mtime in whole milliseconds, or null when this person has no vault yet. */
function vaultIndexMtimeMs(vaultRoot, user) {
  try {
    const mtimeMs = fs.statSync(path.join(userVaultDir(vaultRoot, user), "index.db")).mtimeMs;
    return Number.isFinite(mtimeMs) ? Math.floor(mtimeMs) : null;
  } catch {
    return null;
  }
}

/**
 * Full instructions for a resumed submit, or null on turn 1 so the seed set
 * at conversation creation stays as it is. The freshness cue is included only
 * when the vault file is newer than `last_vault_mtime_ms`, which also covers
 * a legacy NULL on a resumed thread that already has a vault.
 */
async function instructionsForSubmit({
  conv,
  auth,
  conversationId,
  user,
  vaultRoot,
  baseInstructions,
}) {
  if ((await firstUserText(conv)).length === 0) return null;
  const stored = auth.conversationRow(conversationId)?.lastVaultMtimeMs ?? null;
  const mtime = vaultIndexMtimeMs(vaultRoot, user);
  const vaultAdvanced = mtime !== null && (stored === null || mtime > stored);
  return baseInstructions + (vaultAdvanced ? VAULT_FRESHNESS_CUE : "");
}

/** Records the vault mtime after a submit so the next resume can see whether it moved. */
function recordVaultMtime(auth, conversationId, userId, vaultRoot, user) {
  auth.setLastVaultMtimeMs(conversationId, userId, vaultIndexMtimeMs(vaultRoot, user));
}

/** The client-facing text of an entry: its text blocks joined, never thinking blocks. */
function entryText(record) {
  const message = Array.isArray(record.model) ? record.model[0] : record.model;
  if (typeof message?.content === "string") return message.content;
  const blocks = Array.isArray(message?.content) ? message.content : [];
  return blocks
    .filter((block) => block.type === "text")
    .map((block) => block.text)
    .join("\n");
}

/** The client-facing text of a (possibly partial) assistant message: text blocks only, never thinking. */
function assistantText(message) {
  const blocks = Array.isArray(message?.content) ? message.content : [];
  return blocks
    .filter((block) => block.type === "text")
    .map((block) => block.text)
    .join("\n");
}

/** Maps a durable entry record to the client-facing JSON shape (oldest first). */
function toClientEntry(record) {
  const message = Array.isArray(record.model) ? record.model[0] : record.model;
  const text = entryText(record);
  return {
    id: record.id,
    kind:
      record.kind === "pi.user"
        ? "user"
        : record.kind === "pi.assistant"
          ? "assistant"
          : record.kind,
    content: typeof message?.content === "string" ? message.content : text,
  };
}

/** Host-only view of the durable log: same entries plus thinking and tool activity. */
function toHostLogEntry(record) {
  const message = Array.isArray(record.model) ? record.model[0] : record.model;
  const blocks = Array.isArray(message?.content) ? message.content : [];
  const text = blocks
    .filter((block) => block.type === "text")
    .map((block) => block.text)
    .join("\n");
  const thinking = blocks
    .filter((block) => block.type === "thinking")
    .map((block) => block.thinking)
    .join("\n");
  const toolCalls = blocks
    .filter((block) => block.type === "toolCall")
    .map((block) => ({ name: block.name, arguments: block.arguments }));
  const entry = {
    id: record.id,
    kind:
      record.kind === "pi.user"
        ? "user"
        : record.kind === "pi.assistant"
          ? "assistant"
          : record.kind,
    content: typeof message?.content === "string" ? message.content : text,
  };
  if (thinking.length > 0) entry.thinking = thinking;
  if (toolCalls.length > 0) entry.toolCalls = toolCalls;
  if (record.kind === "pi.tool-result") {
    entry.toolResult = {
      tool: message?.toolName,
      output: text,
      isError: message?.isError === true,
    };
  }
  return entry;
}

/**
 * Durable conversation lifecycle for one server process.
 *
 * Callers pass an authenticated user and get back a status and JSON body.
 * A submit that passes `res` streams the reply itself and returns
 * `{ streamed: true }`. History, titles, resumed instructions, and the
 * vault-freshness cue stay behind this interface.
 *
 * @param {object} deps
 * @param {object} deps.harness
 * @param {object} deps.storage
 * @param {object} deps.auth
 * @param {{ provider: string, modelId: string }} deps.model
 * @param {string} deps.thinkingLevel
 * @param {string} deps.skillInstructions
 * @param {string} deps.vaultRoot
 * @param {number} [deps.maxTurns]
 */
export function createConversations(deps) {
  const { harness, storage, auth, model, thinkingLevel, skillInstructions, vaultRoot } = deps;
  const maxTurns = deps.maxTurns ?? 10;
  const baseInstructions = skillInstructions + HOST_MEMORY_INSTRUCTIONS;

  function displayTitle(row) {
    if (typeof row.title === "string" && row.title.length > 0) return row.title;
    if (typeof row.autoTitle === "string" && row.autoTitle.length > 0) return row.autoTitle;
    return "New conversation";
  }

  async function getConversation(id, userId) {
    const numId = Number(id);
    if (!Number.isInteger(numId) || numId < 1) return undefined;
    const conv = await harness.conversation(numId, BACKGROUND_CONTEXT);
    if (!conv) return undefined;
    // A conversation belongs to exactly one user; anyone else sees nothing.
    // `userId === null` is the host's own debug view, exempt from scoping.
    if (userId !== null && !auth.owns(numId, userId)) return undefined;
    return conv;
  }

  async function seedConversation(user) {
    const conv = await harness.createConversation(
      { ownership: { kind: "ownerless" } },
      BACKGROUND_CONTEXT,
    );
    auth.ownConversation(conv.id, user.id);
    await conv.configure(
      {
        model,
        thinkingLevel,
        // Every new conversation is Satori: the skill entry file is the
        // instruction seed, so the skill's own logic governs the session.
        // The host appends only how to reach this person's memory vault.
        instructions: baseInstructions,
        maxTurns,
      },
      BACKGROUND_CONTEXT,
    );
    return conv;
  }

  /**
   * Streams one reply over server-sent events: `delta` frames carry new
   * assistant text as the harness commits partial answers, `reset` clears
   * any pre-tool draft text when a new assistant generation supersedes it,
   * `message` always carries the authoritative final text once the run
   * settles, and `done` ends the stream. Only text blocks are ever sent.
   * Thinking stays server-side.
   */
  async function streamReply(res, conv, conversationId, prompt) {
    res.writeHead(200, {
      "Content-Type": "text/event-stream",
      "Cache-Control": "no-cache, no-transform",
      Connection: "keep-alive",
    });
    res.flushHeaders?.();

    let closed = false;
    res.on("close", () => {
      closed = true;
      if (!settled) {
        Promise.resolve(conv.abort(BACKGROUND_CONTEXT)).catch(() => {});
      }
    });

    /** Frames are written strictly in the order they are captured. */
    let writes = Promise.resolve();
    const writeFrame = (event, data) => {
      const frame = `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
      writes = writes.then(() => {
        if (!closed) res.write(frame);
      });
    };

    let settled = false;
    let sentText = "";
    let sentGenKey = null;
    const watch = await conv.watch(BACKGROUND_CONTEXT);
    watch.start(async (call) => {
      if (settled || call.kind !== "value") return;
      const live = call.value.docs?.["pi.live"];
      const gen = live?.generation;
      if (!gen) return;
      const text = assistantText(gen.message);
      const genKey = `${live?.run?.taskId ?? ""}:${gen.attempt ?? 0}`;

      if (sentText.length > 0 && (genKey !== sentGenKey || !text.startsWith(sentText))) {
        writeFrame("reset", {});
        sentText = "";
      }

      if (text.length > sentText.length && text.startsWith(sentText)) {
        writeFrame("delta", { text: text.slice(sentText.length) });
        sentText = text;
        sentGenKey = genKey;
      }
    });

    try {
      const submission = await conv.submit({ type: "input", content: prompt }, BACKGROUND_CONTEXT);
      const record = await submission.wait(BACKGROUND_CONTEXT);
      settled = true;
      await writes;

      if (record.answer !== undefined) {
        const found = await storage.entry(conversationId, record.answer, BACKGROUND_CONTEXT);
        writeFrame("message", { text: found?.entry ? entryText(found.entry) : "" });
      }
      writeFrame("done", { status: record.status });
      await writes;
    } catch (err) {
      console.error("stream error:", err);
      writeFrame("error", { message: "The reply stream ended unexpectedly." });
      await writes;
    } finally {
      closed = true;
      await watch.stop();
      res.end();
    }
  }

  async function finishSubmit(conv, conversationId, user) {
    await rememberAutoTitle(auth, conv, conversationId, user.id);
    recordVaultMtime(auth, conversationId, user.id, vaultRoot, user);
  }

  return {
    async list(user) {
      const conversations = [];
      for (const row of auth.conversationRows(user.id)) {
        const conv = await harness.conversation(row.id, BACKGROUND_CONTEXT);
        if (!conv) continue;
        conversations.push({ id: row.id, title: displayTitle(row) });
      }
      return { status: 200, body: conversations };
    },

    async create(user) {
      const conv = await seedConversation(user);
      return { status: 200, body: { id: conv.id } };
    },

    async onboarding(user) {
      const conv = await seedConversation(user);
      const title = "Welcome to Satori";
      auth.renameConversation(conv.id, user.id, title);
      auth.markOnboarded(user.id);
      const safeName =
        user.name.replace(/[\u0000-\u001f\u007f]/g, " ").trim().slice(0, 64) || "friend";
      const prompt =
        `Hello Satori, my name is ${safeName} and it is my first time here. ` +
        `I am new to this, so can you introduce yourself to me, explain what this space is best used for, ` +
        `and what I can do here, and then start my onboarding?`;
      return { status: 200, body: { id: conv.id, title, prompt } };
    },

    async rename(user, id, rawTitle) {
      const conv = await getConversation(id, user.id);
      if (!conv) return { status: 404, body: { error: "Conversation not found" } };
      if (typeof rawTitle !== "string") return { status: 400, body: { error: "title must be a string" } };
      const title = rawTitle.replace(/[\u0000-\u001f\u007f]/g, " ").trim();
      if (title.length === 0 || title.length > 120) {
        return { status: 400, body: { error: "title must be 1 to 120 characters" } };
      }
      const numId = Number(id);
      auth.renameConversation(numId, user.id, title);
      return { status: 200, body: { id: numId, title } };
    },

    async remove(user, id) {
      const conv = await getConversation(id, user.id);
      if (!conv) return { status: 404, body: { error: "Conversation not found" } };
      const numId = Number(id);
      try {
        await conv.abort(BACKGROUND_CONTEXT);
      } catch {
        // Safe if no run is active on this conversation.
      }
      auth.deleteConversation(numId, user.id);
      return { status: 200, body: { ok: true } };
    },

    async entries(user, id, searchParams) {
      const conv = await getConversation(id, user.id);
      if (!conv) return { status: 404, body: { error: "Conversation not found" } };
      return presentHistory(conv, searchParams, toClientEntry);
    },

    async log(id, searchParams) {
      const conv = await getConversation(id, null);
      if (!conv) return { status: 404, body: { error: "Conversation not found" } };
      return presentHistory(conv, searchParams, toHostLogEntry);
    },

    /**
     * Runs one turn. Pass `res` to stream SSE; otherwise the return value is
     * the JSON body the router should send.
     */
    async submit(user, id, prompt, res) {
      const conv = await getConversation(id, user.id);
      if (!conv) return { status: 404, body: { error: "Conversation not found" } };
      if (typeof prompt !== "string" || prompt.length === 0) {
        return { status: 400, body: { error: "prompt must be a non-empty string" } };
      }
      const conversationId = Number(id);
      const refreshed = await instructionsForSubmit({
        conv,
        auth,
        conversationId,
        user,
        vaultRoot,
        baseInstructions,
      });
      // Turn 1 keeps the instructions seeded at creation. A resumed turn
      // refreshes them, with a vault-freshness cue only when the vault moved.
      await conv.configure(
        refreshed === null
          ? { model, thinkingLevel }
          : { model, thinkingLevel, instructions: refreshed },
        BACKGROUND_CONTEXT,
      );
      if (res) {
        await streamReply(res, conv, conversationId, prompt);
        await finishSubmit(conv, conversationId, user);
        return { streamed: true };
      }
      const submission = await conv.submit(
        { type: "input", content: prompt },
        BACKGROUND_CONTEXT,
      );
      const settled = await submission.wait(BACKGROUND_CONTEXT);
      await finishSubmit(conv, conversationId, user);
      return { status: 200, body: { status: settled.status, submissionId: submission.id } };
    },
  };
}
