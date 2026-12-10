import { test } from "node:test";
import assert from "node:assert/strict";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";

import { fauxAssistantMessage } from "@earendil-works/pi-ai";

import {
  bootTestServer,
  createConversation,
  createSkillFixture,
  getEntries,
  getHostLog,
  registerUser,
  submitPrompt,
  tempDbPath,
  tempDir,
} from "./helpers.js";

/** Sentence the resumed model must see when the vault file is newer than the last turn. */
const VAULT_FRESHNESS = "The memory vault has changed since this conversation's previous turn.";

function echoFreshness(seedMarker) {
  return (context) => {
    const systems = (context.messages ?? []).filter((message) => message.role === "system");
    const current = JSON.stringify(systems.at(-1) ?? "");
    if (!current.includes(seedMarker)) return fauxAssistantMessage("seeded: no");
    return fauxAssistantMessage(
      current.includes(VAULT_FRESHNESS) ? "vault-fresh: yes" : "vault-fresh: no",
    );
  };
}

function signalStep(summary) {
  return {
    toolCalls: [
      {
        name: "vault_log_signal",
        arguments: {
          theme: "career autonomy vs family obligation",
          layer: "signal",
          summary,
        },
      },
    ],
  };
}

/**
 * Fifty-five scripted turns: the first turn writes a user entry, a system
 * entry, and an assistant entry, and every later turn writes a user entry
 * and an assistant entry, so the durable log passes the old 100-entry cap.
 */
const LONG_TURNS = 55;

test("bare entries and log keep the opening turn after the durable log passes 100 entries", async () => {
  const server = await bootTestServer({
    stubResponses: Array.from({ length: LONG_TURNS }, () => ({ text: "ack" })),
  });
  try {
    const jar = await registerUser(server, "Ada");
    const { id } = await createConversation(server, jar);
    for (let turn = 0; turn < LONG_TURNS; turn++) {
      await submitPrompt(server, jar, id, turn === 0 ? "opening-turn" : `later-turn-${turn}`);
    }

    const entries = await getEntries(server, jar, id);
    assert.ok(Array.isArray(entries), "bare /entries must stay a JSON array");
    assert.ok(entries.length > 100, `expected more than 100 entries, got ${entries.length}`);
    assert.ok(
      entries.some((entry) => entry.kind === "user" && entry.content === "opening-turn"),
      "the opening turn must not be dropped from /entries",
    );
    assert.ok(
      entries.some((entry) => entry.kind === "user" && entry.content === `later-turn-${LONG_TURNS - 1}`),
      "the latest turn must still be present in /entries",
    );

    const log = await getHostLog(server, jar, id);
    assert.ok(Array.isArray(log), "bare /log must stay a JSON array");
    assert.ok(log.length > 100, `expected more than 100 log entries, got ${log.length}`);
    assert.ok(
      log.some((entry) => entry.kind === "user" && entry.content === "opening-turn"),
      "the opening turn must not be dropped from /log",
    );
  } finally {
    await server.close();
  }
});

async function getJson(server, path, headers) {
  const res = await fetch(`http://127.0.0.1:${server.port}${path}`, { headers });
  return { status: res.status, body: await res.json() };
}

/** Walks `?limit=` pages until `nextCursor` is null and returns every item. */
async function readPages(server, path, headers, limit) {
  const items = [];
  let cursor;
  let pages = 0;
  do {
    const params = new URLSearchParams({ limit: String(limit) });
    if (cursor) params.set("cursor", JSON.stringify(cursor));
    const { status, body } = await getJson(server, `${path}?${params}`, headers);
    assert.equal(status, 200);
    assert.ok(!Array.isArray(body), "limit/cursor reads return an envelope, not an array");
    assert.ok(Array.isArray(body.items));
    items.push(...body.items);
    cursor = body.nextCursor;
    pages += 1;
    assert.ok(pages < 20, "pagination did not terminate");
  } while (cursor);
  return items;
}

test("entries and log accept limit and cursor and return a page envelope", async () => {
  const turns = 4;
  const server = await bootTestServer({
    stubResponses: Array.from({ length: turns }, () => ({ text: "ack" })),
  });
  try {
    const jar = await registerUser(server, "Ada");
    const { id } = await createConversation(server, jar);
    for (let turn = 0; turn < turns; turn++) {
      await submitPrompt(server, jar, id, `page-turn-${turn}`);
    }

    const entriesPath = `/api/conversations/${id}/entries`;
    const logPath = `/api/conversations/${id}/log`;
    const userHeaders = { Cookie: jar.header() };
    const hostHeaders = {
      Cookie: jar.header(),
      Authorization: "Bearer test-host-token",
    };

    const bareEntries = await getEntries(server, jar, id);
    const pagedEntries = await readPages(server, entriesPath, userHeaders, 3);
    assert.deepEqual(pagedEntries, bareEntries);

    const bareLog = await getHostLog(server, jar, id);
    const pagedLog = await readPages(server, logPath, hostHeaders, 3);
    assert.deepEqual(pagedLog, bareLog);

    const first = await getJson(server, `${entriesPath}?limit=3`, userHeaders);
    assert.equal(first.body.items.length, 3);
    assert.ok(first.body.nextCursor, "a short page of a longer history has a nextCursor");

    const badLimit = await getJson(server, `${entriesPath}?limit=0`, userHeaders);
    assert.equal(badLimit.status, 400);
    const badCursor = await getJson(server, `${entriesPath}?cursor=not-json`, userHeaders);
    assert.equal(badCursor.status, 400);
  } finally {
    await server.close();
  }
});

async function listConversations(server, jar) {
  const { status, body } = await getJson(server, "/api/conversations", { Cookie: jar.header() });
  assert.equal(status, 200);
  return body;
}

test("a conversation keeps its auto title from the first message across a restart", async () => {
  const dbPath = await tempDbPath();
  const opening =
    "I have been carrying something heavy for weeks and I would like to talk through it with you tonight";
  const expected = "I have been carrying something heavy for weeks and I would l…";
  const first = await bootTestServer({
    dbPath,
    stubResponses: [{ text: "I hear you." }, { text: "Take your time." }],
  });
  let jar;
  let titledId;
  let emptyId;
  try {
    jar = await registerUser(first, "Ada");
    const titled = await createConversation(first, jar);
    titledId = titled.id;
    await submitPrompt(first, jar, titledId, opening);
    await submitPrompt(first, jar, titledId, "A later message should not retitle this.");
    emptyId = (await createConversation(first, jar)).id;
    assert.deepEqual(await listConversations(first, jar), [
      { id: emptyId, title: "New conversation" },
      { id: titledId, title: expected },
    ]);
  } finally {
    await first.close();
  }

  const second = await bootTestServer({
    dbPath,
    stubResponses: [{ text: "Still here." }],
  });
  try {
    assert.deepEqual(await listConversations(second, jar), [
      { id: emptyId, title: "New conversation" },
      { id: titledId, title: expected },
    ]);
  } finally {
    await second.close();
  }
});

async function assistantReply(server, jar, conversationId) {
  const entries = await getEntries(server, jar, conversationId);
  const replies = entries.filter((entry) => entry.kind === "assistant");
  return { entries, reply: replies[replies.length - 1] };
}

test("a resumed conversation hears about a newer vault write once, and the first turn does not", async () => {
  const skill = await createSkillFixture();
  const server = await bootTestServer({
    skillPath: skill.root,
    stubResponses: [
      signalStep("Chooses work over the family table."),
      { text: "I hear you." },
      echoFreshness(skill.seedMarker),
      signalStep("The family table came up again after the first talk."),
      { text: "Kept." },
      echoFreshness(skill.seedMarker),
      echoFreshness(skill.seedMarker),
    ],
  });
  try {
    const jar = await registerUser(server, "Ada");
    const newer = await createConversation(server, jar);
    await submitPrompt(server, jar, newer.id, "I keep choosing work over the family table.");

    const older = await createConversation(server, jar);
    const opening = "Hello from the first turn.";
    await submitPrompt(server, jar, older.id, opening);
    const first = await assistantReply(server, jar, older.id);
    assert.equal(first.reply?.content, "vault-fresh: no");
    assert.ok(
      first.entries.some((entry) => entry.kind === "user" && entry.content === opening),
    );
    assert.equal(
      first.entries.some(
        (entry) => entry.kind === "user" && String(entry.content).includes(VAULT_FRESHNESS),
      ),
      false,
    );

    await submitPrompt(server, jar, newer.id, "Something new landed in the vault.");
    const resumedPrompt = "What changed while I was away?";
    await submitPrompt(server, jar, older.id, resumedPrompt);
    const resumed = await assistantReply(server, jar, older.id);
    assert.equal(resumed.reply?.content, "vault-fresh: yes");
    assert.ok(
      resumed.entries.some((entry) => entry.kind === "user" && entry.content === resumedPrompt),
    );
    assert.equal(
      resumed.entries.some(
        (entry) => entry.kind === "user" && String(entry.content).includes(VAULT_FRESHNESS),
      ),
      false,
    );

    await submitPrompt(server, jar, older.id, "And if nothing else was written?");
    const again = await assistantReply(server, jar, older.id);
    assert.equal(again.reply?.content, "vault-fresh: no");
  } finally {
    await server.close();
  }
});

test("a legacy resumed conversation with no stored vault mtime is cued once when a vault exists", async () => {
  const skill = await createSkillFixture();
  const dbPath = await tempDbPath();
  const vaultRoot = path.join(await tempDir("satoriweb-vault-"), "vaults");
  const first = await bootTestServer({
    dbPath,
    vaultRoot,
    skillPath: skill.root,
    stubResponses: [
      signalStep("A signal written before the older thread is resumed."),
      { text: "I hear you." },
      echoFreshness(skill.seedMarker),
    ],
  });
  let jar;
  let olderId;
  try {
    jar = await registerUser(first, "Ada");
    const newer = await createConversation(first, jar);
    await submitPrompt(first, jar, newer.id, "Please remember this for later.");
    olderId = (await createConversation(first, jar)).id;
    await submitPrompt(first, jar, olderId, "This is the opening of the older thread.");
    const opening = await assistantReply(first, jar, olderId);
    assert.equal(opening.reply?.content, "vault-fresh: no");
  } finally {
    await first.close();
  }

  const authDb = new DatabaseSync(path.join(path.dirname(dbPath), "auth.sqlite"));
  try {
    authDb.prepare("UPDATE conversations SET last_vault_mtime_ms = NULL WHERE id = ?").run(olderId);
  } finally {
    authDb.close();
  }

  const second = await bootTestServer({
    dbPath,
    vaultRoot,
    skillPath: skill.root,
    stubResponses: [echoFreshness(skill.seedMarker), echoFreshness(skill.seedMarker)],
  });
  try {
    await submitPrompt(second, jar, olderId, "I am picking this thread back up.");
    const resumed = await assistantReply(second, jar, olderId);
    assert.equal(resumed.reply?.content, "vault-fresh: yes");
    assert.equal(
      resumed.entries.some(
        (entry) => entry.kind === "user" && String(entry.content).includes(VAULT_FRESHNESS),
      ),
      false,
    );

    await submitPrompt(second, jar, olderId, "Checking in one more time.");
    const once = await assistantReply(second, jar, olderId);
    assert.equal(once.reply?.content, "vault-fresh: no");
  } finally {
    await second.close();
  }
});
