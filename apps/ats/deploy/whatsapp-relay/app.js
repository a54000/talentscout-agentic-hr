// The relay's HTTP API (TS-E8-01), separate from WhatsApp so it can be tested with a fake client.
"use strict";

const express = require("express");
const { tokenOk, safe } = require("./relay");

const errText = error => safe(error && (error.message || error), 200);

/**
 * state: { isReady, latestQr, latestQrDataUrl, latestQrAt } (updated by the WhatsApp client events)
 * client: the whatsapp-web.js client (getChats, getChatById, sendMessage, pupPage)
 */
function createApp({ token, state, client, recentGroups, inbox, defaultGroupId = "" }) {
  const app = express();
  app.disable("x-powered-by");
  app.use(express.json({ limit: "2mb" }));

  function checkToken(req, res) {
    if (tokenOk(req.headers.authorization, token)) return true;
    res.status(401).json({ ok: false, error: "Unauthorized" });
    return false;
  }

  app.get("/healthz", (req, res) => {
    res.json({ ok: true, ready: state.isReady });
  });

  app.get("/qr", (req, res) => {
    if (!checkToken(req, res)) return;
    if (state.isReady) return res.json({ ok: true, ready: true, message: "WhatsApp relay is already ready." });
    if (!state.latestQrDataUrl) {
      return res.status(404).json({
        ok: false,
        ready: false,
        error: "QR is not available yet. Restart the relay or wait for WhatsApp Web to request a new QR."
      });
    }
    const ageSeconds = state.latestQrAt ? Math.max(0, Math.round((Date.now() - state.latestQrAt.getTime()) / 1000)) : null;
    res.json({
      ok: true,
      ready: false,
      qr: state.latestQr,
      qr_data_url: state.latestQrDataUrl,
      age_seconds: ageSeconds
    });
  });

  app.get("/groups", async (req, res) => {
    if (!checkToken(req, res)) return;
    if (!state.isReady) return res.status(503).json({ ok: false, error: "WhatsApp client not ready" });

    const mergeRecentGroups = groups => {
      const byId = new Map();
      (groups || []).forEach(group => {
        if (group && group.id) byId.set(group.id, group);
      });
      recentGroups.forEach(group => {
        if (group && group.id && !byId.has(group.id)) byId.set(group.id, group);
      });
      return Array.from(byId.values()).sort((a, b) => String(a.name || "").localeCompare(String(b.name || "")));
    };

    try {
      const chats = await client.getChats();
      const groups = chats
        .filter(c => c.isGroup)
        .map(c => ({ name: c.name, id: c.id._serialized }));
      res.json({ ok: true, groups: mergeRecentGroups(groups) });
    } catch (error) {
      console.error(`Failed to load groups via client.getChats, trying Store fallback: ${errText(error)}`);
      try {
        const groups = await client.pupPage.evaluate(() => {
          const chatStore = window.Store && window.Store.Chat;
          const models = chatStore && typeof chatStore.getModelsArray === "function"
            ? chatStore.getModelsArray()
            : [];
          return models
            .filter(chat => chat && (chat.isGroup || (chat.id && chat.id.server === "g.us")))
            .map(chat => {
              const id = chat.id && (chat.id._serialized || (chat.id.user && chat.id.server ? `${chat.id.user}@${chat.id.server}` : ""));
              const name = chat.name || chat.formattedTitle || chat.__x_name || chat.__x_formattedTitle || "";
              return { name, id };
            })
            .filter(group => group.id);
        });
        res.json({ ok: true, groups: mergeRecentGroups(groups), fallback: true });
      } catch (fallbackError) {
        console.error(`Failed to load groups via Store fallback: ${errText(fallbackError)}`);
        const groups = mergeRecentGroups([]);
        if (groups.length) return res.json({ ok: true, groups, fallback: true, recent_only: true });
        res.status(500).json({ ok: false, error: "Failed to load groups" });
      }
    }
  });

  app.post("/send", async (req, res) => {
    if (!checkToken(req, res)) return;
    if (!state.isReady) {
      console.error("SEND rejected: WhatsApp client not ready");
      return res.status(503).json({ ok: false, error: "WhatsApp client not ready" });
    }

    const body = req.body || {};
    const groupId = typeof body.group_id === "string" && body.group_id ? body.group_id : defaultGroupId;
    const raw = body.text !== undefined ? body.text : body.message;
    const message = typeof raw === "string" ? raw : "";

    if (!groupId) return res.status(400).json({ ok: false, error: "Missing group_id" });
    // Internal group reports only. Messages to candidates come with UC-003, behind the opt-out registry.
    if (!/^[\w.-]+@g\.us$/.test(groupId)) return res.status(400).json({ ok: false, error: "group_id must be a WhatsApp group (…@g.us)" });
    if (!message.trim()) return res.status(400).json({ ok: false, error: "Missing message" });

    try {
      console.log(`SEND requested group=${safe(groupId)} chars=${message.length}`); // never the text
      let sent = null;
      try {
        const chat = await client.getChatById(groupId);
        console.log(`SEND chat resolved group=${safe(groupId)} isGroup=${!!chat.isGroup}`);
        sent = await chat.sendMessage(message);
      } catch (chatError) {
        console.error(`SEND chat.sendMessage failed, trying client.sendMessage fallback: ${errText(chatError)}`);
        sent = await client.sendMessage(groupId, message);
      }
      const messageId = sent && sent.id ? sent.id._serialized || sent.id.id || "" : "";
      if (!messageId) {
        console.error(`SEND warning group=${safe(groupId)} returned no message id; WhatsApp may have rejected or queued the message.`);
      }
      console.log(`SEND success group=${safe(groupId)} message_id=${safe(messageId)}`);
      res.json({ ok: true, message_id: messageId, warning: messageId ? "" : "WhatsApp returned no message id. Check group permissions and relay phone delivery." });
    } catch (error) {
      console.error(`Failed to send message: ${errText(error)}`);
      res.status(500).json({ ok: false, error: "Failed to send message" });
    }
  });

  // TS-E8-01: inbound direct messages for TalentScout, oldest first. Page with ?after=<next>&limit=<n>.
  // `gap: true` means messages were dropped (inbox full or older than the TTL) since that cursor.
  app.get("/inbound", (req, res) => {
    if (!checkToken(req, res)) return;
    const after = Number.parseInt(String(req.query.after || "0"), 10);
    const limit = Number.parseInt(String(req.query.limit || "100"), 10);
    const page = inbox.since(Number.isFinite(after) ? after : 0, Number.isFinite(limit) ? limit : 100);
    res.set("Cache-Control", "no-store");
    res.json({ ok: true, ready: state.isReady, ...page });
  });

  return app;
}

module.exports = { createApp };
