// WhatsApp side: the whatsapp-web.js client, reading history, and the
// human-paced send. This file never sends anything on its own: humanSend()
// is only called from the Telegram "Send" button handler.
const path = require('path');
const { Client, LocalAuth } = require('whatsapp-web.js');
const { config } = require('./config');
const { sleep, randInt, typingDelayMs } = require('./util');

function createClient() {
  const puppeteer = { headless: true };
  if (config.browserPath) puppeteer.executablePath = config.browserPath;
  if (process.platform !== 'win32') puppeteer.args = ['--no-sandbox', '--disable-setuid-sandbox'];

  const options = {
    authStrategy: new LocalAuth({ dataPath: path.join(config.dataDir, 'wwebjs_auth') }),
    webVersionCache: { type: 'local', path: path.join(config.dataDir, 'wwebjs_cache') },
    puppeteer,
  };
  if (config.phoneNumber) {
    options.pairWithPhoneNumber = { phoneNumber: config.phoneNumber, showNotification: true };
  }
  return new Client(options);
}

// Only real 1:1 chats. Groups (@g.us), status (status@broadcast),
// broadcast lists and channels (@newsletter) are all ignored.
function isOneToOne(chatId) {
  return typeof chatId === 'string' && (chatId.endsWith('@c.us') || chatId.endsWith('@lid'));
}

// Turn a whatsapp-web.js Message into a plain line of text for Claude.
// Returns null for things that aren't really messages (system notices, calls…).
function messageText(msg) {
  const caption = msg.body ? `: ${msg.body}` : '';
  switch (msg.type) {
    case 'chat':
      return msg.body || null;
    case 'image':
      return `[photo${caption}]`;
    case 'video':
      return `[video${caption}]`;
    case 'ptt':
    case 'audio':
      return '[voice message]';
    case 'sticker':
      return '[sticker]';
    case 'document':
      return `[document${caption}]`;
    case 'location':
      return '[location]';
    case 'vcard':
    case 'multi_vcard':
      return '[contact card]';
    case 'revoked':
      return '[deleted message]';
    case 'poll_creation':
      return '[poll]';
    default:
      return null;
  }
}

function simplify(msg) {
  const text = messageText(msg);
  if (!text) return null;
  return { id: msg.id?._serialized, fromMe: !!msg.fromMe, time: msg.timestamp, text };
}

// My own sent messages to this contact (typed text only, newest last).
async function getMyHistory(chat, count) {
  const msgs = await chat.fetchMessages({ limit: count, fromMe: true });
  return msgs
    .filter((m) => m.type === 'chat' && m.body && m.body.trim())
    .map((m) => ({ text: m.body.slice(0, 500), time: m.timestamp }));
}

async function getConvo(chat, count) {
  const msgs = await chat.fetchMessages({ limit: count });
  return msgs.map(simplify).filter(Boolean);
}

// Samples of my writing across my most recent 1:1 chats, for contacts
// with no history (new conversations / unsaved numbers).
async function getGlobalSamples(client, { chats = 20, perChat = 12 } = {}) {
  const all = await client.getChats();
  const recent = all
    .filter((c) => !c.isGroup && isOneToOne(c.id._serialized))
    .sort((a, b) => (b.timestamp || 0) - (a.timestamp || 0))
    .slice(0, chats);
  const samples = [];
  for (const chat of recent) {
    try {
      samples.push(...(await getMyHistory(chat, perChat)));
    } catch (err) {
      console.warn(`[wa] could not read history for one chat: ${err.message}`);
    }
    await sleep(randInt(300, 900)); // don't hammer WhatsApp Web
  }
  return samples;
}

async function getContactInfo(msg, chat) {
  let name = chat.name || msg.from;
  let isSaved = false;
  let number = '';
  try {
    const contact = await msg.getContact();
    isSaved = !!contact.isMyContact;
    name = contact.name || contact.pushname || contact.number || name;
    number = contact.number || '';
  } catch (err) {
    console.warn(`[wa] could not load contact info: ${err.message}`);
  }
  return { name, isSaved, number };
}

let presenceTimer = null;
function goOfflineSoon(client) {
  clearTimeout(presenceTimer);
  presenceTimer = setTimeout(() => {
    client.sendPresenceUnavailable().catch(() => {});
  }, randInt(8000, 25000));
}

// Send like a person would: open the chat (blue ticks now, not earlier),
// pause, show "typing…" for a realistic time, send, then go back offline.
async function humanSend(client, chatId, text) {
  const chat = await client.getChatById(chatId);
  await chat.sendSeen();
  await sleep(randInt(1200, 3500));
  await chat.sendStateTyping();
  await sleep(typingDelayMs(text));
  const sent = await client.sendMessage(chatId, text, { sendSeen: false });
  await chat.clearState().catch(() => {});
  goOfflineSoon(client);
  return sent;
}

module.exports = {
  createClient,
  isOneToOne,
  simplify,
  getMyHistory,
  getConvo,
  getGlobalSamples,
  getContactInfo,
  humanSend,
  goOfflineSoon,
};
