// TS-E8-01 HTTP API tests with a fake WhatsApp client: node --test (needs express only).
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { createApp } = require("./app");
const { Inbox } = require("./relay");

const TOKEN = "t".repeat(32);
const AUTH = { Authorization: `Bearer ${TOKEN}` };

async function withServer(deps, fn) {
  const sent = [];
  const client = {
    getChatById: async (id) => ({ isGroup: id.endsWith("@g.us"), sendMessage: async (t) => (sent.push({ id, t }), { id: { _serialized: "msg-1" } }) }),
    sendMessage: async () => ({ id: { _serialized: "msg-2" } }),
    getChats: async () => [],
  };
  const app = createApp({ token: TOKEN, state: { isReady: true }, client, recentGroups: new Map(), inbox: new Inbox(), ...deps });
  const server = app.listen(0, "127.0.0.1");
  await new Promise((r) => server.once("listening", r));
  const base = `http://127.0.0.1:${server.address().port}`;
  try {
    await fn(base, sent);
  } finally {
    server.close();
  }
}

test("inbound: token required", async () => {
  await withServer({}, async (base) => {
    assert.equal((await fetch(`${base}/inbound`)).status, 401);
    assert.equal((await fetch(`${base}/inbound`, { headers: { Authorization: "Bearer wrong" } })).status, 401);
  });
});

test("inbound: sender, time and text, then the cursor moves on", async () => {
  const inbox = new Inbox();
  inbox.add({ id: "m1", from: "919800001234@c.us", text: "Yes, available from January", timestamp: 1796205600 });
  await withServer({ inbox }, async (base) => {
    const res = await fetch(`${base}/inbound?after=0`, { headers: AUTH });
    assert.equal(res.status, 200);
    assert.equal(res.headers.get("cache-control"), "no-store");
    const body = await res.json();
    assert.equal(body.items.length, 1);
    const [m] = body.items;
    assert.deepEqual([m.from, m.text, m.at], ["919800001234", "Yes, available from January", new Date(1796205600 * 1000).toISOString()]);
    const again = await (await fetch(`${base}/inbound?after=${body.next}`, { headers: AUTH })).json();
    assert.deepEqual(again.items, []);
  });
});

test("send: groups only, string text, token required", async () => {
  await withServer({}, async (base, sent) => {
    const post = (body, headers = AUTH) =>
      fetch(`${base}/send`, { method: "POST", headers: { "Content-Type": "application/json", ...headers }, body: JSON.stringify(body) });
    assert.equal((await post({ group_id: "1203630000@g.us", text: "x" }, {})).status, 401);
    assert.equal((await post({ group_id: "919800001234@c.us", text: "hello" })).status, 400);
    assert.equal((await post({ group_id: "1203630000@g.us", text: { $ne: 1 } })).status, 400);
    const ok = await post({ group_id: "1203630000@g.us", text: "Daily report" });
    assert.equal(ok.status, 200);
    assert.deepEqual(sent, [{ id: "1203630000@g.us", t: "Daily report" }]);
  });
});

test("healthz: open, says whether WhatsApp is ready", async () => {
  await withServer({ state: { isReady: false } }, async (base) => {
    assert.deepEqual(await (await fetch(`${base}/healthz`)).json(), { ok: true, ready: false });
  });
});
