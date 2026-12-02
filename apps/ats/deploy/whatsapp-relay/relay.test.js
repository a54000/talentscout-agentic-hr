// TS-E8-01 relay tests: node --test (no dependencies). Synthetic numbers and text only.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { spawnSync } = require("node:child_process");
const path = require("node:path");
const { loadConfig, tokenOk, safe, maskNumber, isDirectInbound, Inbox } = require("./relay");

const TOKEN = "t".repeat(32);

test("no token: config refuses", () => {
  assert.throws(() => loadConfig({}), /WHATSAPP_RELAY_TOKEN must be set/);
  assert.throws(() => loadConfig({ WHATSAPP_RELAY_TOKEN: "short" }), /at least 24/);
  assert.equal(loadConfig({ WHATSAPP_RELAY_TOKEN: TOKEN }).token, TOKEN);
});

test("no token: the relay process exits before loading WhatsApp, on localhost too", () => {
  const env = { PATH: process.env.PATH, RELAY_HOST: "127.0.0.1" };
  const run = spawnSync(process.execPath, [path.join(__dirname, "server.js")], { env, encoding: "utf8", timeout: 10000 });
  assert.equal(run.status, 1);
  assert.match(run.stderr, /Refusing to start/);
});

test("token check: exact bearer only", () => {
  assert.equal(tokenOk(`Bearer ${TOKEN}`, TOKEN), true);
  assert.equal(tokenOk(`Bearer ${TOKEN}x`, TOKEN), false);
  assert.equal(tokenOk(TOKEN, TOKEN), false);
  assert.equal(tokenOk(undefined, TOKEN), false);
  assert.equal(tokenOk("", TOKEN), false);
});

test("log values: one line, controls and quotes escaped, bounded", () => {
  const forged = 'abc\nSEND success group=x" \r\u2028end';
  const out = safe(forged);
  assert.ok(!/[\n\r\u2028]/.test(out));
  assert.ok(out.includes('\\"') && out.includes("\\n"));
  assert.equal(safe("x".repeat(500)).length, 120);
  assert.equal(safe(null), "");
});

test("masked sender shows the last 4 digits only", () => {
  assert.equal(maskNumber("919800001234@c.us"), "…1234");
  assert.equal(maskNumber(""), "");
});

test("only direct messages from people go to the inbox", () => {
  assert.equal(isDirectInbound({ from: "919800001234@c.us" }), true);
  assert.equal(isDirectInbound({ from: "919800001234@c.us", fromMe: true }), false);
  assert.equal(isDirectInbound({ from: "120363000000000000@g.us" }), false);
  assert.equal(isDirectInbound({ from: "status@broadcast" }), false);
  assert.equal(isDirectInbound({ from: "919800001234@c.us", isStatus: true }), false);
  assert.equal(isDirectInbound(null), false);
});

test("inbox: sender, time and text, paged by cursor", () => {
  const inbox = new Inbox({ now: () => Date.parse("2026-12-02T10:00:00Z") });
  inbox.add({ id: "m1", from: "919800001234@c.us", text: "Yes, still interested", timestamp: 1796205600 });
  inbox.add({ id: "m2", from: "919800005678@c.us", text: "STOP" });
  const first = inbox.since(0, 1);
  assert.deepEqual(
    { from: first.items[0].from, text: first.items[0].text, at: first.items[0].at },
    { from: "919800001234", text: "Yes, still interested", at: new Date(1796205600 * 1000).toISOString() }
  );
  assert.equal(first.next, 1);
  const second = inbox.since(first.next, 10);
  assert.deepEqual(second.items.map((m) => m.id), ["m2"]);
  assert.equal(second.items[0].at, "2026-12-02T10:00:00.000Z"); // no WhatsApp timestamp: receive time
  assert.deepEqual(inbox.since(second.next).items, []);
  assert.equal(inbox.since(second.next).next, 2);
  assert.equal(second.gap, false);
});

test("inbox: bounded size and age; a reader that fell behind is told", () => {
  let now = Date.parse("2026-12-02T10:00:00Z");
  const inbox = new Inbox({ max: 3, ttlMs: 3600 * 1000, now: () => now });
  for (let i = 1; i <= 5; i++) inbox.add({ id: `m${i}`, from: "919800001234@c.us", text: `msg ${i}` });
  const page = inbox.since(0);
  assert.deepEqual(page.items.map((m) => m.id), ["m3", "m4", "m5"]);
  assert.equal(page.gap, true);
  assert.equal(inbox.since(2).gap, false);
  now += 2 * 3600 * 1000;
  assert.deepEqual(inbox.since(0).items, []);
});
