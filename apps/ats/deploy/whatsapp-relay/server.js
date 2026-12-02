const { loadConfig, safe, maskNumber, isDirectInbound, Inbox } = require("./relay");

// TS-E8-01: no token, no relay - on every host, localhost included. Checked before WhatsApp loads.
let config;
try {
  config = loadConfig(process.env);
} catch (error) {
  console.error(`Refusing to start: ${error.message}`);
  process.exit(1);
}
const qrcodeTerminal = require("qrcode-terminal");
const qrcode = require("qrcode");
const { Client, LocalAuth } = require("whatsapp-web.js");
const { createApp } = require("./app");
const { port: PORT, host: HOST, token: TOKEN, authPath: AUTH_PATH, defaultGroupId: DEFAULT_GROUP_ID } = config;
// Replies from candidates (UC-003) wait here, in memory only, until TalentScout reads them.
const inbox = new Inbox({ max: config.inboxMax, ttlMs: config.inboxTtlMs });
const errText = error => safe(error && (error.message || error), 200);

// Shared with the HTTP API (app.js); updated by the WhatsApp client events below.
const state = { isReady: false, latestQr: "", latestQrDataUrl: "", latestQrAt: null };
const recentGroups = new Map();

const client = new Client({
  authStrategy: new LocalAuth({
    dataPath: AUTH_PATH
  }),
  puppeteer: {
    headless: true,
    executablePath: process.env.PUPPETEER_EXECUTABLE_PATH || undefined,
    args: [
      "--no-sandbox",
      "--disable-setuid-sandbox",
      "--disable-dev-shm-usage",
      "--disable-gpu",
      "--disable-extensions",
      "--disable-background-networking",
      "--disable-sync",
      "--disable-default-apps",
      "--no-first-run"
    ]
  }
});

client.on("qr", async qr => {
  state.isReady = false;
  state.latestQr = qr;
  state.latestQrAt = new Date();
  try {
    state.latestQrDataUrl = await qrcode.toDataURL(qr, { margin: 1, width: 280 });
  } catch (error) {
    state.latestQrDataUrl = "";
    console.error(`Failed to generate QR data URL: ${errText(error)}`);
  }
  console.log("Scan this QR using WhatsApp -> Settings -> Linked devices -> Link a device:");
  qrcodeTerminal.generate(qr, { small: true });
});

client.on("authenticated", () => {
  console.log("WhatsApp authenticated.");
});

client.on("ready", () => {
  state.isReady = true;
  state.latestQr = "";
  state.latestQrDataUrl = "";
  state.latestQrAt = null;
  console.log("WhatsApp relay ready.");
});

client.on("auth_failure", msg => {
  state.isReady = false;
  console.error(`WhatsApp authentication failed: ${safe(msg)}`);
});

client.on("disconnected", reason => {
  state.isReady = false;
  console.error(`WhatsApp disconnected: ${safe(reason)}`);
});

async function rememberGroupFromMessage(message, source) {
  const groupId = message && message.from && String(message.from).endsWith("@g.us") ? message.from : "";
  if (!groupId) return;
  let name = "";
  try {
    const chat = await message.getChat();
    name = chat && chat.name ? chat.name : "";
  } catch (error) {
    console.error(`Failed to read group chat metadata from ${safe(source)}: ${errText(error)}`);
  }
  const record = {
    name: name || groupId,
    id: groupId,
    source,
    seen_at: new Date().toISOString()
  };
  recentGroups.set(groupId, record);
  console.log(`GROUP seen source=${safe(source)} id=${safe(groupId)}`); // the name is user text: not logged
}

client.on("message", message => {
  if (isDirectInbound(message)) {
    inbox.add({ id: message.id && message.id._serialized, from: message.from, text: message.body,
      timestamp: message.timestamp, type: message.type, hasMedia: message.hasMedia });
    // Never the text or the full number: the sender's last 4 digits and the length only.
    console.log(`INBOUND from=${maskNumber(message.from)} type=${safe(message.type, 20)} chars=${String(message.body || "").length}`);
    return;
  }
  rememberGroupFromMessage(message, "message").catch(error => {
    console.error(`Failed to remember group from message: ${errText(error)}`);
  });
});

client.on("message_create", message => {
  rememberGroupFromMessage(message, "message_create").catch(error => {
    console.error(`Failed to remember group from message_create: ${errText(error)}`);
  });
});

process.on("unhandledRejection", error => {
  console.error(`Unhandled rejection: ${errText(error)}`);
});

process.on("uncaughtException", error => {
  console.error(`Uncaught exception: ${errText(error)}`);
});

client.initialize().catch(error => {
  console.error(`Client initialize failed: ${errText(error)}`);
});

const app = createApp({ token: TOKEN, state, client, recentGroups, inbox, defaultGroupId: DEFAULT_GROUP_ID });
app.listen(PORT, HOST, () => {
  console.log(`WhatsApp relay listening on http://${HOST}:${PORT}`);
});
