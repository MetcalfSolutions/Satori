import fs from "node:fs";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { createHash, createHmac, randomBytes, scryptSync, timingSafeEqual } from "node:crypto";

/**
 * SatoriWeb identity: accounts, session cookies, conversation ownership, and
 * the registration invite gate, in one sibling SQLite database (`auth.sqlite`)
 * next to the conversation database.
 *
 * PINs are stored only as a random salt and an scrypt hash. Sessions stay
 * stateless HMAC cookies keyed by a `session-secret` file in the same
 * directory, so existing `satoriweb_session` cookies survive restarts and the
 * one-time migration off `users.json`. Conversation rows also keep the
 * generated `auto_title` and the vault mtime last seen by a submit.
 */

const AUTH_DB_FILE = "auth.sqlite";
const LEGACY_STORE_FILE = "users.json";
const SESSION_SECRET_FILE = "session-secret";
const SESSION_COOKIE = "satoriweb_session";
const SESSION_TTL_MS = 30 * 24 * 60 * 60 * 1000;
const SCRYPT_KEYLEN = 64;
const MAX_FAILED_ATTEMPTS = 10;
const WINDOW_MS = 15 * 60 * 1000;

/** True when `bind` is a loopback address (IPv4 127/8, IPv6 ::1, localhost). */
function isLoopbackBind(bind) {
  const value = String(bind ?? "").trim().toLowerCase();
  if (value === "localhost" || value === "::1") return true;
  const mapped = value.replace(/^::ffff:/, "");
  if (/^127\.\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(mapped)) return true;
  return false;
}

/**
 * The registration policy for a deployment.
 *
 * @param {{bind: string, inviteCodes?: string[], allowOpenSignup?: boolean}} config
 * @returns {{mode: "open" | "invite" | "closed", inviteRequired: boolean}}
 */
function signupPolicy(config) {
  const codes = config.inviteCodes ?? [];
  if (codes.length > 0) return { mode: "invite", inviteRequired: true };
  if (config.allowOpenSignup === true) return { mode: "open", inviteRequired: false };
  if (isLoopbackBind(config.bind)) return { mode: "open", inviteRequired: false };
  return { mode: "closed", inviteRequired: true };
}

function sha256(text) {
  return createHash("sha256").update(String(text), "utf8").digest();
}

/** Every configured code is hashed and compared, so timing does not reveal which one matched. */
function codeMatches(presented, codes) {
  const presentedDigest = sha256(presented);
  let matches = false;
  for (const code of codes) {
    const expectedDigest = sha256(code);
    if (expectedDigest.length === presentedDigest.length && timingSafeEqual(expectedDigest, presentedDigest)) {
      matches = true;
    }
  }
  return matches;
}

/** The request's source IP, normalizing IPv4-mapped IPv6 addresses. Never trusts forwarded headers. */
export function requestIp(req) {
  const raw = req?.socket?.remoteAddress ?? "";
  return String(raw).replace(/^::ffff:/, "");
}

function createRegistrationGate(config) {
  const codes = (config.inviteCodes ?? []).filter((code) => code.length > 0);
  const policy = signupPolicy(config);
  const maxFailed = config.maxFailedAttempts ?? MAX_FAILED_ATTEMPTS;
  const windowMs = config.windowMs ?? WINDOW_MS;
  /** ip -> {count, windowStart} */
  const failures = new Map();

  function failureBudget(ip) {
    const now = Date.now();
    const entry = failures.get(ip);
    if (!entry || now - entry.windowStart >= windowMs) {
      failures.set(ip, { count: 0, windowStart: now });
      return { count: 0, windowStart: now };
    }
    return entry;
  }

  function rateLimitedResult(ip) {
    if (failureBudget(ip).count >= maxFailed) {
      return {
        ok: false,
        status: 429,
        error: "Too many failed attempts. Try again later.",
      };
    }
    return null;
  }

  function recordFailure(ip) {
    failureBudget(ip).count += 1;
  }

  return {
    policy,
    checkRegistration(attempt) {
      const limited = rateLimitedResult(attempt.ip);
      if (limited) return limited;
      if (policy.mode === "closed") {
        return {
          ok: false,
          status: 403,
          error: "Signups are closed on this server. Ask your host for an invite code.",
        };
      }
      if (policy.mode === "open") return { ok: true };

      const presented = typeof attempt.inviteCode === "string" ? attempt.inviteCode : "";
      if (presented.length === 0 || !codeMatches(presented, codes)) {
        recordFailure(attempt.ip);
        return {
          ok: false,
          status: 403,
          error: "That invite code is not valid.",
        };
      }
      return { ok: true };
    },
    checkSignIn(ip) {
      return rateLimitedResult(ip) ?? { ok: true };
    },
    recordFailure,
  };
}

function hashPin(pin) {
  const salt = randomBytes(16);
  const hash = scryptSync(pin, salt, SCRYPT_KEYLEN);
  return { salt: salt.toString("hex"), hash: hash.toString("hex") };
}

function pinMatches(pin, saltHex, hashHex) {
  const expected = Buffer.from(hashHex, "hex");
  const actual = scryptSync(pin, Buffer.from(saltHex, "hex"), expected.length);
  return expected.length === actual.length && timingSafeEqual(expected, actual);
}

function nameKey(name) {
  return String(name ?? "").trim().toLowerCase();
}

function toPublicUser(user) {
  return {
    id: Number(user.id),
    name: user.name,
    onboarded: user.onboarded === true || user.onboarded === 1,
  };
}

function sign(secret, payload) {
  return createHmac("sha256", secret).update(payload).digest("hex");
}

function issueSessionToken(secret, userId) {
  const payload = `${userId}.${Date.now() + SESSION_TTL_MS}`;
  return `${payload}.${sign(secret, payload)}`;
}

function verifySessionToken(secret, token) {
  if (typeof token !== "string") return null;
  const parts = token.split(".");
  if (parts.length !== 3) return null;
  const [userIdText, expiresText, mac] = parts;
  const payload = `${userIdText}.${expiresText}`;
  const expected = Buffer.from(sign(secret, payload), "hex");
  const actual = Buffer.from(mac, "hex");
  if (expected.length !== mac.length / 2 || expected.length !== actual.length) return null;
  if (!timingSafeEqual(expected, actual)) return null;
  const userId = Number(userIdText);
  const expiresAt = Number(expiresText);
  if (!Number.isInteger(userId) || !Number.isInteger(expiresAt)) return null;
  if (Date.now() >= expiresAt) return null;
  return userId;
}

function parseCookies(header) {
  const cookies = {};
  if (typeof header !== "string") return cookies;
  for (const part of header.split(";")) {
    const pair = part.trim();
    const eq = pair.indexOf("=");
    if (eq > 0) cookies[pair.slice(0, eq)] = pair.slice(eq + 1);
  }
  return cookies;
}

function isSecureRequest(req) {
  if (req?.socket?.encrypted) return true;
  const proto = req?.headers?.["x-forwarded-proto"];
  if (typeof proto !== "string") return false;
  return proto.split(",")[0].trim().toLowerCase() === "https";
}

function sessionCookie(token, secure = false) {
  const maxAge = token === "" ? 0 : Math.floor(SESSION_TTL_MS / 1000);
  const secureAttr = secure ? "; Secure" : "";
  return `${SESSION_COOKIE}=${token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=${maxAge}${secureAttr}`;
}

function sessionTokenFrom(req) {
  return parseCookies(req.headers.cookie)[SESSION_COOKIE] ?? null;
}

function chmodOwnerOnly(filePath) {
  try {
    fs.chmodSync(filePath, 0o600);
  } catch {
    // Non-POSIX or already gone: auth still functions, and stat shows the mode.
  }
}

/** Loads the existing session secret, or creates one. Always leaves the file mode 0600. */
function loadSessionSecret(dataDir) {
  const secretPath = path.join(dataDir, SESSION_SECRET_FILE);
  if (fs.existsSync(secretPath)) {
    const secret = fs.readFileSync(secretPath);
    chmodOwnerOnly(secretPath);
    return secret;
  }
  const secret = randomBytes(32);
  fs.writeFileSync(secretPath, secret, { mode: 0o600 });
  chmodOwnerOnly(secretPath);
  return secret;
}

function corruptLegacy(detail) {
  const error = new Error(
    `Refusing to boot: ${LEGACY_STORE_FILE} is corrupt and cannot be migrated (${detail})`,
  );
  error.code = "ELEGACYCORRUPT";
  return error;
}

function readLegacyStore(storePath) {
  const text = fs.readFileSync(storePath, "utf8");
  let parsed;
  try {
    parsed = JSON.parse(text);
  } catch (err) {
    throw corruptLegacy(err.message);
  }
  if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw corruptLegacy("expected an object");
  }
  if (parsed.users !== undefined && !Array.isArray(parsed.users)) {
    throw corruptLegacy("users must be an array");
  }
  if (
    parsed.nextUserId !== undefined &&
    (!Number.isInteger(parsed.nextUserId) || parsed.nextUserId < 1)
  ) {
    throw corruptLegacy("nextUserId must be a positive integer");
  }
  const conversations = parsed.conversations ?? {};
  const conversationTitles = parsed.conversationTitles ?? {};
  if (
    conversations === null ||
    typeof conversations !== "object" ||
    Array.isArray(conversations) ||
    conversationTitles === null ||
    typeof conversationTitles !== "object" ||
    Array.isArray(conversationTitles)
  ) {
    throw corruptLegacy("conversations and conversationTitles must be objects");
  }

  const users = [];
  for (const [index, user] of (parsed.users ?? []).entries()) {
    if (user === null || typeof user !== "object" || Array.isArray(user)) {
      throw corruptLegacy(`user ${index} is not an object`);
    }
    if (!Number.isInteger(user.id) || user.id < 1) {
      throw corruptLegacy(`user ${index} has an invalid id`);
    }
    if (typeof user.name !== "string" || user.name.trim().length === 0) {
      throw corruptLegacy(`user ${index} has an invalid name`);
    }
    if (typeof user.pinSalt !== "string" || user.pinSalt.length === 0) {
      throw corruptLegacy(`user ${index} is missing pinSalt`);
    }
    if (typeof user.pinHash !== "string" || user.pinHash.length === 0) {
      throw corruptLegacy(`user ${index} is missing pinHash`);
    }
    users.push(user);
  }

  return {
    nextUserId: parsed.nextUserId ?? 1,
    users,
    conversations,
    conversationTitles,
  };
}

function ensureSchema(db) {
  db.exec("PRAGMA journal_mode = WAL");
  db.exec("PRAGMA foreign_keys = ON");
  db.exec(`
    CREATE TABLE IF NOT EXISTS users (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      name TEXT NOT NULL,
      name_key TEXT NOT NULL UNIQUE,
      pin_salt TEXT NOT NULL,
      pin_hash TEXT NOT NULL,
      onboarded INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS conversations (
      id INTEGER PRIMARY KEY,
      user_id INTEGER NOT NULL REFERENCES users(id),
      title TEXT,
      auto_title TEXT,
      last_vault_mtime_ms INTEGER
    );
    CREATE INDEX IF NOT EXISTS conversations_user_id ON conversations(user_id);
  `);
  ensureConversationColumns(db);
  const version = db.prepare("PRAGMA user_version").get().user_version;
  if (version === 0) {
    db.exec("PRAGMA user_version = 1");
  } else if (version !== 1) {
    throw new Error(`Refusing to boot: auth.sqlite has user_version ${version}, expected 1`);
  }
}

/**
 * Adds conversation columns introduced after the first `user_version = 1`
 * databases. Existing files keep that version; the new columns are nullable.
 */
function ensureConversationColumns(db) {
  const names = new Set(
    db.prepare("PRAGMA table_info(conversations)").all().map((column) => column.name),
  );
  if (!names.has("auto_title")) {
    db.exec("ALTER TABLE conversations ADD COLUMN auto_title TEXT");
  }
  if (!names.has("last_vault_mtime_ms")) {
    db.exec("ALTER TABLE conversations ADD COLUMN last_vault_mtime_ms INTEGER");
  }
}

/** Raises the users AUTOINCREMENT counter so the next id is `nextUserId`. */
function assignUserSequence(db, nextUserId) {
  const desired = nextUserId - 1;
  if (desired <= 0) return;
  const row = db.prepare("SELECT seq FROM sqlite_sequence WHERE name = 'users'").get();
  if (!row) {
    db.prepare("INSERT INTO sqlite_sequence (name, seq) VALUES ('users', ?)").run(desired);
  } else if (Number(row.seq) < desired) {
    db.prepare("UPDATE sqlite_sequence SET seq = ? WHERE name = 'users'").run(desired);
  }
}

function legacyMatchesDatabase(db, users) {
  for (const user of users) {
    const row = db.prepare("SELECT name FROM users WHERE id = ?").get(user.id);
    if (!row || row.name !== user.name) return false;
  }
  return true;
}

function archiveLegacyStore(storePath) {
  fs.renameSync(storePath, `${storePath}.bak`);
}

/**
 * Copies `users.json` into the auth database once, inside one transaction,
 * then renames the flat file to `users.json.bak`. A corrupt file throws
 * before any archive, so the operator still has the original.
 */
function migrateLegacyStore(db, dataDir) {
  const storePath = path.join(dataDir, LEGACY_STORE_FILE);
  if (!fs.existsSync(storePath)) return;

  const legacy = readLegacyStore(storePath);
  const existing = db.prepare("SELECT COUNT(*) AS n FROM users").get().n;
  if (existing > 0) {
    if (!legacyMatchesDatabase(db, legacy.users)) {
      throw new Error(
        `Refusing to boot: ${LEGACY_STORE_FILE} does not match the existing auth database`,
      );
    }
    archiveLegacyStore(storePath);
    return;
  }

  const insertUser = db.prepare(`
    INSERT INTO users (id, name, name_key, pin_salt, pin_hash, onboarded)
    VALUES (?, ?, ?, ?, ?, ?)
  `);
  const insertConversation = db.prepare(`
    INSERT INTO conversations (id, user_id, title) VALUES (?, ?, ?)
  `);
  const userIds = new Set(legacy.users.map((user) => user.id));

  db.exec("BEGIN IMMEDIATE");
  try {
    for (const user of legacy.users) {
      insertUser.run(
        user.id,
        user.name,
        nameKey(user.name),
        user.pinSalt,
        user.pinHash,
        user.onboarded === false ? 0 : 1,
      );
    }
    for (const [key, ownerId] of Object.entries(legacy.conversations)) {
      const id = Number(key);
      const owner = Number(ownerId);
      if (!Number.isInteger(id) || id < 1 || !Number.isInteger(owner) || !userIds.has(owner)) {
        throw corruptLegacy(`conversation ${key} has an invalid owner`);
      }
      const title = legacy.conversationTitles[key];
      insertConversation.run(id, owner, typeof title === "string" ? title : null);
    }
    assignUserSequence(db, legacy.nextUserId);
    db.exec("COMMIT");
  } catch (err) {
    db.exec("ROLLBACK");
    if (err.code === "ELEGACYCORRUPT") throw err;
    throw corruptLegacy(err.message);
  }
  archiveLegacyStore(storePath);
}

function conversationId(value) {
  const id = Number(value);
  if (!Number.isInteger(id) || id < 1) return null;
  return id;
}

function presentConversation(row) {
  if (!row) return null;
  return {
    id: Number(row.id),
    title: row.title ?? null,
    autoTitle: row.auto_title ?? null,
    lastVaultMtimeMs: row.last_vault_mtime_ms == null ? null : Number(row.last_vault_mtime_ms),
  };
}

/**
 * Opens the auth database in `dataDir`, migrating a legacy `users.json` once.
 * Caller must `close()` the handle. Boot throws on corrupt legacy JSON.
 *
 * @param {object} options
 * @param {string} options.dataDir
 * @param {string} options.bind
 * @param {string[]} [options.inviteCodes]
 * @param {boolean} [options.allowOpenSignup]
 * @param {number} [options.maxFailedAttempts]
 * @param {number} [options.windowMs]
 */
export function openAuth(options) {
  const dataDir = options.dataDir;
  fs.mkdirSync(dataDir, { recursive: true });
  const db = new DatabaseSync(path.join(dataDir, AUTH_DB_FILE));
  let secret;
  try {
    ensureSchema(db);
    migrateLegacyStore(db, dataDir);
    chmodOwnerOnly(path.join(dataDir, AUTH_DB_FILE));
    secret = loadSessionSecret(dataDir);
  } catch (err) {
    db.close();
    throw err;
  }

  const gate = createRegistrationGate(options);

  const userByKey = db.prepare(
    "SELECT id, name, pin_salt, pin_hash, onboarded FROM users WHERE name_key = ?",
  );
  const userByIdStmt = db.prepare(
    "SELECT id, name, pin_salt, pin_hash, onboarded FROM users WHERE id = ?",
  );
  const insertUser = db.prepare(`
    INSERT INTO users (name, name_key, pin_salt, pin_hash, onboarded)
    VALUES (?, ?, ?, ?, 0)
  `);
  const markOnboardedStmt = db.prepare("UPDATE users SET onboarded = 1 WHERE id = ? AND onboarded = 0");
  const ownConversationStmt = db.prepare(`
    INSERT INTO conversations (id, user_id, title)
    VALUES (?, ?, NULL)
    ON CONFLICT(id) DO UPDATE SET user_id = excluded.user_id
  `);
  const ownedIdsStmt = db.prepare(
    "SELECT id FROM conversations WHERE user_id = ? AND id >= 1 ORDER BY id DESC",
  );
  const titleStmt = db.prepare("SELECT title FROM conversations WHERE id = ?");
  const conversationRowStmt = db.prepare(
    "SELECT id, title, auto_title, last_vault_mtime_ms FROM conversations WHERE id = ?",
  );
  const conversationRowsStmt = db.prepare(
    `SELECT id, title, auto_title, last_vault_mtime_ms
     FROM conversations WHERE user_id = ? AND id >= 1 ORDER BY id DESC`,
  );
  const setAutoTitleStmt = db.prepare(
    "UPDATE conversations SET auto_title = ? WHERE id = ? AND user_id = ? AND auto_title IS NULL",
  );
  const setVaultMtimeStmt = db.prepare(
    "UPDATE conversations SET last_vault_mtime_ms = ? WHERE id = ? AND user_id = ?",
  );
  const renameStmt = db.prepare("UPDATE conversations SET title = ? WHERE id = ? AND user_id = ?");
  const deleteStmt = db.prepare("DELETE FROM conversations WHERE id = ? AND user_id = ?");
  const ownerStmt = db.prepare("SELECT user_id FROM conversations WHERE id = ?");

  return {
    get policy() {
      return gate.policy;
    },

    checkRegistration(attempt) {
      return gate.checkRegistration(attempt);
    },

    checkSignIn(ip) {
      return gate.checkSignIn(ip);
    },

    recordFailure(ip) {
      gate.recordFailure(ip);
    },

    register(name, pin) {
      const trimmed = String(name ?? "").trim();
      const key = nameKey(trimmed);
      if (userByKey.get(key)) {
        const err = new Error("Name already taken");
        err.taken = true;
        throw err;
      }
      const { salt, hash } = hashPin(pin);
      let result;
      try {
        result = insertUser.run(trimmed, key, salt, hash);
      } catch (err) {
        if (String(err.code ?? "").includes("SQLITE_CONSTRAINT") || /UNIQUE/i.test(err.message ?? "")) {
          const taken = new Error("Name already taken");
          taken.taken = true;
          throw taken;
        }
        throw err;
      }
      return { id: Number(result.lastInsertRowid), name: trimmed, onboarded: false };
    },

    verify(name, pin) {
      if (typeof pin !== "string") return null;
      const user = userByKey.get(nameKey(name));
      if (!user) return null;
      if (!pinMatches(pin, user.pin_salt, user.pin_hash)) return null;
      return toPublicUser(user);
    },

    userById(id) {
      const user = userByIdStmt.get(id);
      return user ? toPublicUser(user) : null;
    },

    markOnboarded(userId) {
      if (!userByIdStmt.get(userId)) return false;
      markOnboardedStmt.run(userId);
      return true;
    },

    ownConversation(conversationIdValue, userId) {
      const id = conversationId(conversationIdValue);
      if (id === null) return;
      ownConversationStmt.run(id, userId);
    },

    ownedConversationIds(userId) {
      return ownedIdsStmt.all(userId).map((row) => Number(row.id));
    },

    titleOf(conversationIdValue) {
      const id = conversationId(conversationIdValue);
      if (id === null) return null;
      const row = titleStmt.get(id);
      return row?.title ?? null;
    },

    conversationRow(conversationIdValue) {
      const id = conversationId(conversationIdValue);
      if (id === null) return null;
      return presentConversation(conversationRowStmt.get(id));
    },

    conversationRows(userId) {
      return conversationRowsStmt.all(userId).map(presentConversation);
    },

    setAutoTitle(conversationIdValue, userId, autoTitle) {
      const id = conversationId(conversationIdValue);
      if (id === null || this.ownerOf(id) !== userId) return false;
      const result = setAutoTitleStmt.run(autoTitle, id, userId);
      return result.changes > 0;
    },

    setLastVaultMtimeMs(conversationIdValue, userId, mtimeMs) {
      const id = conversationId(conversationIdValue);
      if (id === null || this.ownerOf(id) !== userId) return false;
      const result = setVaultMtimeStmt.run(mtimeMs, id, userId);
      return result.changes > 0;
    },

    renameConversation(conversationIdValue, userId, title) {
      const id = conversationId(conversationIdValue);
      if (id === null || this.ownerOf(id) !== userId) return false;
      renameStmt.run(title, id, userId);
      return true;
    },

    deleteConversation(conversationIdValue, userId) {
      const id = conversationId(conversationIdValue);
      if (id === null) return false;
      const result = deleteStmt.run(id, userId);
      return result.changes > 0;
    },

    ownerOf(conversationIdValue) {
      const id = conversationId(conversationIdValue);
      if (id === null) return null;
      const row = ownerStmt.get(id);
      return row ? Number(row.user_id) : null;
    },

    owns(conversationIdValue, userId) {
      return this.ownerOf(conversationIdValue) === userId;
    },

    establishSession(res, user, req) {
      res.setHeader(
        "Set-Cookie",
        sessionCookie(issueSessionToken(secret, user.id), isSecureRequest(req)),
      );
    },

    clearSession(res, req) {
      res.setHeader("Set-Cookie", sessionCookie("", isSecureRequest(req)));
    },

    userFromRequest(req) {
      const userId = verifySessionToken(secret, sessionTokenFrom(req));
      return userId === null ? null : this.userById(userId);
    },

    close() {
      if (db.isOpen) db.close();
    },
  };
}
