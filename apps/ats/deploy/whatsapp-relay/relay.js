// The relay's testable parts (TS-E8-01): start-up config, token check, safe logging and the inbox
// of inbound messages. No WhatsApp or Express here, so `node --test` runs without either.
"use strict";

const crypto = require("node:crypto");

const MIN_TOKEN_LENGTH = 24;

/** Reads the config; throws (the relay refuses to start) when the token is missing or short. */
function loadConfig(env) {
  const token = env.WHATSAPP_RELAY_TOKEN || "";
  if (token.length < MIN_TOKEN_LENGTH) {
    throw new Error(
      `WHATSAPP_RELAY_TOKEN must be set (at least ${MIN_TOKEN_LENGTH} characters). ` +
        "Generate one with: openssl rand -hex 24"
    );
  }
  const int = (name, fallback) => {
    const n = Number.parseInt(env[name] || "", 10);
    return Number.isFinite(n) && n > 0 ? n : fallback;
  };
  return {
    token,
    port: int("PORT", 8090),
    host: env.RELAY_HOST || "127.0.0.1",
    authPath: env.WWEBJS_SESSION_DIR || "/opt/hrguru-whatsapp-relay/.wwebjs_auth",
    defaultGroupId: env.WHATSAPP_GROUP_ID || "",
    inboxMax: int("INBOX_MAX_MESSAGES", 500),
    inboxTtlMs: int("INBOX_TTL_HOURS", 72) * 3600 * 1000,
  };
}

/** Constant-time check of `Authorization: Bearer <token>`. */
function tokenOk(header, token) {
  const expected = Buffer.from(`Bearer ${token}`);
  const given = Buffer.from(String(header || ""));
  return given.length === expected.length && crypto.timingSafeEqual(given, expected);
}

/**
 * For log lines only: one line, no control characters, quotes escaped, at most `max` characters.
 * Message text and contact details are never logged at all; this is for ids and error messages.
 */
function safe(value, max = 120) {
  const text = JSON.stringify(String(value ?? "")).slice(1, -1); // escapes quotes, \n, \r and controls
  return text.replace(/[\u2028\u2029\u0085]/g, " ").slice(0, max);
}

/** Last digits only, e.g. "…4321", for logs that must tell senders apart without exposing them. */
function maskNumber(from) {
  const digits = String(from || "").replace(/\D/g, "");
  return digits ? `…${digits.slice(-4)}` : "";
}

/** A direct message from a person (not a group, broadcast, status or our own message)? */
function isDirectInbound(message) {
  const from = String((message && message.from) || "");
  return !!message && !message.fromMe && from.endsWith("@c.us") && !message.isStatus && !message.broadcast;
}

/**
 * Inbound direct messages, kept in memory only: at most `max`, none older than `ttlMs`.
 * Readers page with a cursor (`seq`) and store what they need; the relay keeps no history on disk.
 */
class Inbox {
  constructor({ max = 500, ttlMs = 72 * 3600 * 1000, now = () => Date.now() } = {}) {
    this.max = max;
    this.ttlMs = ttlMs;
    this.now = now;
    this.items = [];
    this.seq = 0;
  }

  add({ id, from, text, timestamp, type, hasMedia }) {
    this.prune();
    this.seq += 1;
    this.items.push({
      seq: this.seq,
      id: String(id || ""),
      from: String(from || "").replace(/@c\.us$/, ""),
      at: new Date(timestamp ? timestamp * 1000 : this.now()).toISOString(),
      text: String(text || "").slice(0, 4000),
      type: String(type || "chat"),
      hasMedia: !!hasMedia,
      receivedAt: new Date(this.now()).toISOString(),
    });
    if (this.items.length > this.max) this.items.splice(0, this.items.length - this.max);
    return this.seq;
  }

  prune() {
    const cutoff = this.now() - this.ttlMs;
    while (this.items.length && Date.parse(this.items[0].receivedAt) < cutoff) this.items.shift();
  }

  /** Messages after `cursor`, oldest first, at most `limit`; `next` is the cursor for the next call. */
  since(cursor = 0, limit = 100) {
    this.prune();
    const after = Number.isFinite(cursor) && cursor > 0 ? cursor : 0;
    const page = this.items.filter((m) => m.seq > after).slice(0, Math.min(Math.max(limit, 1), 500));
    const next = page.length ? page[page.length - 1].seq : Math.max(after, 0);
    const oldest = this.items.length ? this.items[0].seq : this.seq + 1;
    return { items: page, next, gap: after + 1 < oldest && after < this.seq };
  }
}

module.exports = { loadConfig, tokenOk, safe, maskNumber, isDirectInbound, Inbox, MIN_TOKEN_LENGTH };
