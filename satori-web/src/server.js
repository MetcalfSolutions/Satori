import http from "node:http";
import path from "node:path";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { timingSafeEqual } from "node:crypto";

import { createHarness, modelSelection } from "./harness.js";
import { loadSkillInstructions } from "./skill.js";
import { createVaultTools, createUserVault, assertSafeVaultRoot } from "./vault.js";
import { DEFAULTS } from "./config.js";
import { openAuth, requestIp } from "./auth.js";
import { createConversations } from "./conversations.js";

/**
 * Starts the SatoriWeb HTTP server.
 *
 * @param {object} [options]
 * @param {number} [options.port] Port to listen on (0 picks a free port).
 * @param {string} [options.host] Bind address. Defaults to loopback.
 * @param {string} [options.bind] Bind address alias, as resolved from SATOWEB_BIND by readConfig.
 * @param {string} [options.dbPath] SQLite storage path.
 * @param {string} [options.skillPath] Satori skill clone directory.
 * @param {string} [options.vaultRoot] Root directory of the per-user memory vaults.
 * @param {string} [options.provider] Model provider id ("opencode-go", "gemini", "anthropic", "openai", "openrouter", or "stub").
 * @param {string} [options.modelId] Model id. Defaults to glm-5.3.
 * @param {string} [options.thinkingLevel] Thinking level. Defaults to "medium".
 * @param {Array} [options.stubResponses] Scripted responses for the stub provider.
 * @param {number} [options.stubTokensPerSecond] Stub streaming rate, for deterministic SSE tests.
 * @param {string} [options.hostToken] Host-only debug token; when set, unlocks /api/conversations/:id/log.
 * @param {string[]} [options.inviteCodes] Invite codes required for registration (SATOWEB_INVITE_CODE).
 * @param {boolean} [options.allowOpenSignup] Explicit open-signup opt-in (SATOWEB_ALLOW_OPEN_SIGNUP=1).
 * @returns {Promise<{server: import("node:http").Server, port: number, close: () => Promise<void>}>}
 */
export async function startServer(options = {}) {
  const port = options.port ?? DEFAULTS.port;
  const host = options.host ?? options.bind ?? DEFAULTS.bind;
  const provider = options.provider ?? "opencode-go";
  const model = modelSelection(options);
  const thinkingLevel = options.thinkingLevel ?? DEFAULTS.thinkingLevel;
  const hostToken =
    typeof options.hostToken === "string" && options.hostToken.length > 0
      ? options.hostToken
      : null;

  // Seed instructions come from the skill entry file; a missing skill package
  // is a deployment error and fails the boot loudly.
  const skillPath = options.skillPath ?? DEFAULTS.skillPath;
  const skillInstructions = loadSkillInstructions(skillPath);

  // Each signed-in user's memories live in an isolated vault under this
  // root — never the host's real ~/.satori/memory, which a misconfigured
  // root must not be allowed to reach.
  const vaultRoot = options.vaultRoot ?? DEFAULTS.vaultRoot;
  assertSafeVaultRoot(vaultRoot);

  // Identity lives in a sibling auth database: accounts, invite gate, and the
  // session secret. A legacy users.json is migrated once on open.
  const dataDir = path.dirname(options.dbPath ?? DEFAULTS.dbPath);
  const auth = openAuth({
    dataDir,
    inviteCodes: options.inviteCodes ?? [],
    bind: host,
    allowOpenSignup: options.allowOpenSignup === true,
  });

  // The model's vault tools are scoped to the owner of the conversation they
  // run in: whatever the model asks for, it can only touch that person's vault.
  const vaultTools = createVaultTools({
    vaultRoot,
    userFor: (conversationId) => {
      const ownerId = auth.ownerOf(conversationId);
      return ownerId === null ? null : auth.userById(ownerId);
    },
  });

  let harness;
  let storage;
  try {
    ({ harness, storage } = await createHarness({
      dbPath: options.dbPath,
      provider,
      modelId: model.modelId,
      skillPath,
      extensions: [vaultTools],
      stubResponses: options.stubResponses,
      stubTokensPerSecond: options.stubTokensPerSecond,
    }));
  } catch (err) {
    auth.close();
    throw err;
  }

  const conversations = createConversations({
    harness,
    storage,
    auth,
    model,
    thinkingLevel,
    skillInstructions,
    vaultRoot,
    maxTurns: options.maxTurns,
  });

  /** Establishes a session for `user` on the response. */
  function establishSession(res, user, req) {
    auth.establishSession(res, user, req);
  }

  /** The signed-in user for a request, or null when there is no valid session. */
  function currentUser(req) {
    return auth.userFromRequest(req);
  }

  const MAX_JSON_BODY_BYTES = 1024 * 1024; // 1 MB request-body cap

  /** 500 with a generic client-facing message; the real error is logged server-side only. */
  function sendInternalError(res, err) {
    console.error("internal error:", err);
    sendJson(res, 500, { error: "Internal server error" });
  }

  /** Constant-time Bearer-token check. */
  function bearerMatches(secret, header) {
    if (secret === null || typeof header !== "string") return false;
    const prefix = "Bearer ";
    if (!header.startsWith(prefix)) return false;
    const presented = Buffer.from(header.slice(prefix.length), "utf8");
    const expected = Buffer.from(secret, "utf8");
    return presented.length === expected.length && timingSafeEqual(presented, expected);
  }

  async function readJsonBody(req) {
    let body = "";
    for await (const chunk of req) {
      body += chunk;
      if (body.length > MAX_JSON_BODY_BYTES) {
        const err = new Error("Request body exceeds the 1 MB limit");
        err.code = "EBODYTOOLARGE";
        throw err;
      }
    }
    return body.length === 0 ? {} : JSON.parse(body);
  }

  /** Maps a body-reading failure to the client response: 413 when oversized, 400 when malformed. */
  function sendBodyError(res, err) {
    if (err?.code === "EBODYTOOLARGE") {
      sendJson(res, 413, { error: "Request body too large" });
    } else {
      sendJson(res, 400, { error: "Body must be valid JSON" });
    }
  }

  function sendJson(res, status, payload) {
    res.writeHead(status, { "Content-Type": "application/json" });
    res.end(JSON.stringify(payload));
  }

  const PUBLIC_DIR = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "public");

  const STATIC_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
  };

  /** Serves the static chat page (and its assets) from the public directory. */
  async function serveStatic(res, pathname) {
    const relative = pathname === "/" ? "index.html" : pathname.slice(1);
    const filePath = path.join(PUBLIC_DIR, relative);
    if (!filePath.startsWith(PUBLIC_DIR + path.sep)) {
      res.writeHead(404, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ error: "Not Found" }));
      return;
    }
    try {
      const body = await readFile(filePath);
      res.writeHead(200, {
        "Content-Type": STATIC_CONTENT_TYPES[path.extname(filePath)] ?? "application/octet-stream",
        // Prevent both browser and Cloudflare edge caching so Tailscale IP and
        // Cloudflare Tunnel always serve identical HTML/CSS/JS.
        "Cache-Control": "no-store, no-cache, must-revalidate",
        "CDN-Cache-Control": "no-store",
        "Cloudflare-CDN-Cache-Control": "no-store",
      });
      res.end(body);
    } catch {
      res.writeHead(404, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ error: "Not Found" }));
    }
  }

  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url, `http://${req.headers.host || "localhost"}`);

    if (req.method === "GET" && !url.pathname.startsWith("/api/")) {
      await serveStatic(res, url.pathname);
      return;
    }

    // Every chat endpoint sits behind the sign-in gate; only health and the
    // auth surface itself are reachable without a session. The host-only log
    // route is not part of the user surface at all — it answers only to the
    // host token (404 otherwise, indistinguishable from a missing route).
    const isHostLogRoute = /^\/api\/conversations\/\d+\/log$/.test(url.pathname);
    const isPublicApi = url.pathname === "/api/health" || url.pathname.startsWith("/api/auth/");
    const user =
      url.pathname.startsWith("/api/") && !isPublicApi && !isHostLogRoute ? currentUser(req) : null;
    if (url.pathname.startsWith("/api/") && !isPublicApi && !isHostLogRoute && !user) {
      sendJson(res, 401, { error: "Not signed in" });
      return;
    }

    if (isHostLogRoute) {
      const authorized = bearerMatches(hostToken, req.headers.authorization);
      if (!authorized) {
        sendJson(res, 404, { error: "Not Found" });
        return;
      }
    }

    if (req.method === "GET" && url.pathname === "/api/health") {
      sendJson(res, 200, {
        status: "alive",
        service: "satoriweb",
        // The registration policy only: never the invite codes themselves.
        inviteRequired: auth.policy.inviteRequired,
        model: { provider, modelId: model.modelId, thinkingLevel },
      });
      return;
    }

    if (req.method === "GET" && url.pathname === "/api/auth/config") {
      // The public registration policy for the sign-in screen: whether "Create
      // my space" asks for an invite code first. Never the codes themselves.
      sendJson(res, 200, {
        inviteRequired: auth.policy.inviteRequired,
        mode: auth.policy.mode,
      });
      return;
    }

    if (req.method === "POST" && url.pathname === "/api/auth/register") {
      let body;
      try {
        body = await readJsonBody(req);
      } catch (err) {
        sendBodyError(res, err);
        return;
      }
      // The invite gate decides before any account state is touched: closed
      // deployments refuse, invited ones verify the code timing-safely, and
      // a past-budget source IP is refused outright.
      const ip = requestIp(req);
      const gate = auth.checkRegistration({
        ip,
        inviteCode: body.inviteCode,
      });
      if (!gate.ok) {
        sendJson(res, gate.status, { error: gate.error });
        return;
      }
      const name = typeof body.name === "string" ? body.name.trim() : "";
      const pin = typeof body.pin === "string" ? body.pin : "";
      if (name.length === 0 || pin.length === 0) {
        sendJson(res, 400, { error: "name and pin are required" });
        return;
      }
      try {
        const user = auth.register(name, pin);
        establishSession(res, user, req);
        sendJson(res, 200, user);
      } catch (err) {
        if (err.taken) {
          auth.recordFailure(ip);
          sendJson(res, 409, { error: "Name already taken" });
        } else {
          sendInternalError(res, err);
        }
      }
      return;
    }

    if (req.method === "POST" && url.pathname === "/api/auth/signin") {
      let body;
      try {
        body = await readJsonBody(req);
      } catch (err) {
        sendBodyError(res, err);
        return;
      }
      const ip = requestIp(req);
      const gate = auth.checkSignIn(ip);
      if (!gate.ok) {
        sendJson(res, gate.status, { error: gate.error });
        return;
      }
      const user = auth.verify(body.name, body.pin);
      if (!user) {
        auth.recordFailure(ip);
        sendJson(res, 401, { error: "Invalid name or PIN" });
        return;
      }
      establishSession(res, user, req);
      sendJson(res, 200, user);
      return;
    }

    if (req.method === "GET" && url.pathname === "/api/auth/session") {
      const user = currentUser(req);
      if (!user) {
        sendJson(res, 401, { error: "Not signed in" });
        return;
      }
      sendJson(res, 200, user);
      return;
    }

    if (req.method === "POST" && url.pathname === "/api/auth/signout") {
      auth.clearSession(res, req);
      sendJson(res, 200, { ok: true });
      return;
    }

    /* ---------- Memory & Continuity (the signed-in person's own vault) ---------- */

    // Every /api/vault route is scoped to the signed-in user's vault alone:
    // the vault directory is resolved from the session, never from the
    // request, so one user's memory is unreachable from another's session.
    if (url.pathname.startsWith("/api/vault/") || url.pathname === "/api/vault") {
      const vault = createUserVault(vaultRoot, user);

      if (req.method === "GET" && url.pathname === "/api/vault/review") {
        sendJson(res, 200, vault.review());
        return;
      }

      if (req.method === "GET" && url.pathname === "/api/vault/arc") {
        sendJson(res, 200, vault.arc());
        return;
      }

      const entryMatch = url.pathname.match(/^\/api\/vault\/entry\/(\d+)$/);
      if (req.method === "DELETE" && entryMatch) {
        const outcome = vault.forget({ id: Number(entryMatch[1]) });
        if (outcome.error !== undefined) {
          sendJson(res, 400, { error: outcome.error });
          return;
        }
        sendJson(res, 200, outcome.payload);
        return;
      }

      if (req.method === "GET" && url.pathname === "/api/vault/note") {
        const outcome = vault.exportNote();
        if (outcome.error !== undefined) {
          sendInternalError(res, new Error(outcome.error));
          return;
        }
        sendJson(res, 200, outcome.payload);
        return;
      }

      if (req.method === "POST" && url.pathname === "/api/vault/note") {
        let body;
        try {
          body = await readJsonBody(req);
        } catch (err) {
          sendBodyError(res, err);
          return;
        }
        if (typeof body.note !== "string") {
          sendJson(res, 400, { error: "note must be a string" });
          return;
        }
        const outcome = vault.importNote(body.note);
        if (outcome.error !== undefined) {
          sendJson(res, 400, { error: outcome.error });
          return;
        }
        sendJson(res, 200, outcome.payload);
        return;
      }
    }

    if (req.method === "POST" && url.pathname === "/api/onboarding") {
      try {
        const result = await conversations.onboarding(user);
        sendJson(res, result.status, result.body);
      } catch (err) {
        sendInternalError(res, err);
      }
      return;
    }

    if (req.method === "GET" && url.pathname === "/api/conversations") {
      try {
        const result = await conversations.list(user);
        sendJson(res, result.status, result.body);
      } catch (err) {
        sendInternalError(res, err);
      }
      return;
    }

    if (req.method === "POST" && url.pathname === "/api/conversations") {
      try {
        const result = await conversations.create(user);
        sendJson(res, result.status, result.body);
      } catch (err) {
        sendInternalError(res, err);
      }
      return;
    }

    const convMatch = url.pathname.match(/^\/api\/conversations\/(\d+)$/);
    if (req.method === "PATCH" && convMatch) {
      let body;
      try {
        body = await readJsonBody(req);
      } catch (err) {
        sendBodyError(res, err);
        return;
      }
      try {
        const result = await conversations.rename(user, convMatch[1], body.title);
        sendJson(res, result.status, result.body);
      } catch (err) {
        sendInternalError(res, err);
      }
      return;
    }

    if (req.method === "DELETE" && convMatch) {
      try {
        const result = await conversations.remove(user, convMatch[1]);
        sendJson(res, result.status, result.body);
      } catch (err) {
        sendInternalError(res, err);
      }
      return;
    }

    const entriesMatch = url.pathname.match(/^\/api\/conversations\/(\d+)\/entries$/);
    if (req.method === "GET" && entriesMatch) {
      try {
        const result = await conversations.entries(user, entriesMatch[1], url.searchParams);
        sendJson(res, result.status, result.body);
      } catch (err) {
        sendInternalError(res, err);
      }
      return;
    }

    // Host-only debug view of the durable log: includes thinking and tool calls.
    // Never linked from the client UI; the client surface is /entries.
    const logMatch = url.pathname.match(/^\/api\/conversations\/(\d+)\/log$/);
    if (req.method === "GET" && logMatch) {
      try {
        const result = await conversations.log(logMatch[1], url.searchParams);
        sendJson(res, result.status, result.body);
      } catch (err) {
        sendInternalError(res, err);
      }
      return;
    }

    const submitMatch = url.pathname.match(/^\/api\/conversations\/(\d+)\/submit$/);
    if (req.method === "POST" && submitMatch) {
      let body;
      try {
        body = await readJsonBody(req);
      } catch (err) {
        sendBodyError(res, err);
        return;
      }
      try {
        const stream = (req.headers.accept ?? "").includes("text/event-stream") ? res : null;
        const result = await conversations.submit(user, submitMatch[1], body.prompt, stream);
        if (!result.streamed) sendJson(res, result.status, result.body);
      } catch (err) {
        if (res.headersSent) console.error("internal error:", err);
        else sendInternalError(res, err);
      }
      return;
    }

    res.writeHead(404, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ error: "Not Found" }));
  });

  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(port, host, resolve);
  });

  return {
    server,
    port: server.address().port,
    close: async () => {
      try {
        await new Promise((resolve, reject) => {
          server.once("error", reject);
          server.close(resolve);
        });
      } finally {
        auth.close();
        await storage.close();
      }
    },
  };
}

export { startServer as default };

// Boot from environment configuration when executed directly.
if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const { readConfig } = await import("./config.js");
  const config = readConfig();
  console.log(`SatoriWeb listening on http://${config.bind ?? "127.0.0.1"}:${config.port}`);
  await startServer(config);
}
