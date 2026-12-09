// Tests for the safety rules, using fake WhatsApp / Claude / Telegram.
// Run: npm test
const test = require('node:test');
const assert = require('node:assert');
const path = require('path');
const os = require('os');
const fs = require('fs');

process.env.ANTHROPIC_API_KEY = 'test';
process.env.TELEGRAM_BOT_TOKEN = 'test';
process.env.TELEGRAM_OWNER_ID = '42';
process.env.DEBOUNCE_SECONDS = '0';
process.env.MIN_SECONDS_BETWEEN_SENDS = '0';
process.env.MAX_SENDS_PER_HOUR = '2';

// ---- fakes, injected before assistant.js loads them ----
const sent = [];
let convo = [];
let myHistory = [];
const fakeWa = {
  isOneToOne: (id) => id.endsWith('@c.us') || id.endsWith('@lid'),
  simplify: (m) => (m.body ? { fromMe: m.fromMe, time: m.timestamp, text: m.body } : null),
  getConvo: async () => convo,
  getMyHistory: async (_chat, n) => {
    historyCalls.push(n);
    return myHistory;
  },
  getGlobalSamples: async () => [{ text: 'yo', time: 1 }],
  getContactInfo: async () => ({ name: 'Dana', isSaved: true, number: '972500000000' }),
  humanSend: async (_client, chatId, text) => {
    sent.push({ chatId, text });
  },
};
let draftCalls = [];
let profileCalls = 0;
const historyCalls = [];
const fakeClaude = {
  buildStyleProfile: async () => {
    profileCalls++;
    return { summary: 'casual' };
  },
  draftReplies: async (args) => {
    draftCalls.push(args);
    return Array.from({ length: args.count }, (_, i) => ({ text: `draft ${i + 1}`, note: '' }));
  },
};
const src = path.join(__dirname, '..', 'src');
require.cache[require.resolve(path.join(src, 'whatsapp.js'))] = { exports: fakeWa };
require.cache[require.resolve(path.join(src, 'claude.js'))] = { exports: fakeClaude };

const { Assistant } = require('../src/assistant');
const { Store } = require('../src/store');
const { rateLimitWait, typingDelayMs } = require('../src/util');
const { renderCard } = require('../src/telegram');
const { recordUsage, usageSummary } = require('../src/usage');

function fakeTg() {
  return {
    messages: [],
    async showDraft(d) {
      d.tgMessageId = d.tgMessageId || 1;
    },
    async showEditPreview(d) {
      d.previewMsgId = d.previewMsgId || 2;
    },
    async askForEdit() {
      return 99;
    },
    async send(t) {
      this.messages.push(t);
      return { message_id: 3 };
    },
    async deleteMessage() {},
  };
}

function setup() {
  sent.length = 0;
  draftCalls = [];
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'wa-test-'));
  const store = new Store(dir);
  const tg = fakeTg();
  const client = { getChatById: async () => ({ isGroup: false }) };
  const a = new Assistant({ store, tg, client });
  a.ready = true;
  return { a, store, tg };
}

const now = () => Math.floor(Date.now() / 1000);
function incoming(from, body, extra = {}) {
  return {
    from,
    to: 'me@c.us',
    body,
    fromMe: false,
    isStatus: false,
    timestamp: now(),
    getChat: async () => ({ isGroup: from.endsWith('@g.us') }),
    ...extra,
  };
}
const flush = () => new Promise((r) => setTimeout(r, 30));

test('incoming 1:1 message creates a draft but sends nothing', async () => {
  const { a, store } = setup();
  convo = [{ fromMe: true, time: 1, text: 'hey' }, { fromMe: false, time: 2, text: 'what time tmrw?' }];
  myHistory = Array.from({ length: 10 }, (_, i) => ({ text: `m${i}`, time: i }));
  await a.onIncoming(incoming('111@c.us', 'what time tmrw?'));
  await flush();
  const drafts = Object.values(store.data.drafts);
  assert.equal(drafts.length, 1);
  assert.equal(drafts[0].status, 'pending');
  assert.equal(drafts[0].options.length, 1, 'known contact gets 1 option');
  assert.deepEqual(drafts[0].incoming, ['what time tmrw?']);
  assert.equal(sent.length, 0, 'nothing sent without tapping Send');
});

test('groups, status, and my own messages are ignored', async () => {
  const { a, store } = setup();
  await a.onIncoming(incoming('123@g.us', 'group msg'));
  await a.onIncoming(incoming('status@broadcast', 'status', { isStatus: true }));
  await a.onIncoming(incoming('111@c.us', 'mine', { fromMe: true }));
  await a.onIncoming(incoming('123@newsletter', 'channel'));
  await flush();
  assert.equal(Object.keys(store.data.drafts).length, 0);
});

test('new / unsaved contact gets 3 options', async () => {
  const { a, store } = setup();
  convo = [{ fromMe: false, time: 2, text: 'hi is this Orel?' }];
  myHistory = [];
  await a.onIncoming(incoming('222@c.us', 'hi is this Orel?'));
  await flush();
  const d = Object.values(store.data.drafts)[0];
  assert.equal(d.options.length, 3);
  assert.equal(d.isNew, true);
});

test('Send sends exactly once, even on double tap', async () => {
  const { a, store } = setup();
  convo = [{ fromMe: false, time: 2, text: 'yo' }];
  myHistory = Array.from({ length: 5 }, (_, i) => ({ text: `m${i}`, time: i }));
  await a.onIncoming(incoming('333@c.us', 'yo'));
  await flush();
  const d = Object.values(store.data.drafts)[0];
  await Promise.all([a.onCallback('s', d.id, '0'), a.onCallback('s', d.id, '0')]);
  assert.equal(sent.length, 1);
  assert.deepEqual(sent[0], { chatId: '333@c.us', text: 'draft 1' });
  assert.equal(d.status, 'sent');
  assert.match(await a.onCallback('s', d.id, '0'), /already closed/);
  assert.equal(sent.length, 1);
});

test('Skip and Regenerate never send', async () => {
  const { a, store } = setup();
  convo = [{ fromMe: false, time: 2, text: 'yo' }];
  await a.onIncoming(incoming('444@c.us', 'yo'));
  await flush();
  const d = Object.values(store.data.drafts)[0];
  await a.onCallback('r', d.id);
  assert.equal(d.status, 'pending');
  assert.ok(draftCalls.at(-1).avoid.includes('draft 1'), 'regenerate avoids previous drafts');
  await a.onCallback('k', d.id);
  assert.equal(d.status, 'skipped');
  assert.equal(sent.length, 0);
});

test('Edit: typed text is only sent after tapping Send this', async () => {
  const { a, store } = setup();
  convo = [{ fromMe: false, time: 2, text: 'yo' }];
  await a.onIncoming(incoming('555@c.us', 'yo'));
  await flush();
  const d = Object.values(store.data.drafts)[0];
  await a.onCallback('e', d.id);
  await a.onText('my own words', 99);
  assert.equal(d.editedText, 'my own words');
  assert.equal(sent.length, 0, 'typing the edit does not send');
  await a.onCallback('s', d.id, 'e');
  assert.deepEqual(sent, [{ chatId: '555@c.us', text: 'my own words' }]);
});

test('replying from my phone closes the draft', async () => {
  const { a, store } = setup();
  convo = [{ fromMe: false, time: 2, text: 'yo' }];
  await a.onIncoming(incoming('666@c.us', 'yo'));
  await flush();
  const d = Object.values(store.data.drafts)[0];
  await a.onOwnMessage({ fromMe: true, to: '666@c.us' });
  assert.equal(d.status, 'answered_on_phone');
  assert.match(await a.onCallback('s', d.id, '0'), /already closed/);
  assert.equal(sent.length, 0);
});

test('muted contacts get no drafts; paused gets no drafts', async () => {
  const { a, store } = setup();
  store.data.muted['777@c.us'] = 'X';
  await a.onIncoming(incoming('777@c.us', 'yo'));
  store.data.paused = true;
  await a.onIncoming(incoming('888@c.us', 'yo'));
  await flush();
  assert.equal(Object.keys(store.data.drafts).length, 0);
});

test('hourly send limit blocks extra sends', async () => {
  const { a, store } = setup();
  store.data.sendLog = [Date.now() - 1000, Date.now() - 2000]; // limit is 2/hour in this test
  convo = [{ fromMe: false, time: 2, text: 'yo' }];
  await a.onIncoming(incoming('999@c.us', 'yo'));
  await flush();
  const d = Object.values(store.data.drafts)[0];
  assert.match(await a.onCallback('s', d.id, '0'), /Safety limit/);
  assert.equal(sent.length, 0);
  assert.equal(d.status, 'pending');
});

test('rate limit and typing delay helpers', () => {
  const t = 10_000_000;
  assert.equal(rateLimitWait([], t, 30, 8000), 0);
  assert.equal(rateLimitWait([t - 3000], t, 30, 8000), 5000);
  const d = typingDelayMs('hello');
  assert.ok(d >= 2500 && d <= 12500);
});

test('card escapes HTML and hides buttons once sent', () => {
  const card = renderCard({
    id: 'a', contactName: '<b>x</b>', number: '', isSaved: true, isNew: false,
    incoming: ['1 < 2'], options: [{ text: 'a & b', note: '' }], status: 'pending',
  });
  assert.match(card.text, /&lt;b&gt;x&lt;\/b&gt;/);
  assert.match(card.text, /a &amp; b/);
  assert.ok(card.reply_markup.inline_keyboard.length > 0);
  const sentCard = renderCard({
    id: 'a', contactName: 'x', number: '', isSaved: true, isNew: false,
    incoming: ['hi'], options: [{ text: 'a', note: '' }], status: 'sent', sentText: 'a',
  });
  assert.equal(sentCard.reply_markup.inline_keyboard.length, 0);
});

test('stickers get no automatic draft; "Write a draft" makes one', async () => {
  const { a, store } = setup();
  convo = [{ fromMe: false, time: 2, text: '[sticker]' }];
  await a.onIncoming(incoming('121@c.us', 'x'));
  await flush();
  const d = Object.values(store.data.drafts)[0];
  assert.equal(d.noDraft, true);
  assert.equal(draftCalls.length, 0, 'no Claude call for a sticker');
  const card = renderCard(d);
  assert.match(JSON.stringify(card.reply_markup), /d:/);
  await a.onCallback('d', d.id);
  assert.equal(draftCalls.length, 1);
  assert.equal(d.options.length, 1);
  assert.equal(d.noDraft, false);
  assert.equal(sent.length, 0);
});

test('drafts use low effort; Regenerate uses medium', async () => {
  const { a, store } = setup();
  convo = [{ fromMe: false, time: 2, text: 'yo' }];
  await a.onIncoming(incoming('131@c.us', 'yo'));
  await flush();
  assert.equal(draftCalls[0].effort, 'low');
  const d = Object.values(store.data.drafts)[0];
  await a.onCallback('r', d.id);
  assert.equal(draftCalls[1].effort, 'medium');
});

test('profile is cached; examples refresh weekly without a new profile', async () => {
  const { a, store } = setup();
  profileCalls = 0;
  myHistory = Array.from({ length: 10 }, (_, i) => ({ text: `m${i}`, time: i }));
  convo = [{ fromMe: false, time: 2, text: 'yo' }];
  await a.onIncoming(incoming('141@c.us', 'yo'));
  await flush();
  assert.equal(profileCalls, 1);
  await a.onIncoming(incoming('141@c.us', 'again'));
  await flush();
  assert.equal(profileCalls, 1, 'second draft reuses the cached profile');
  const p = store.data.profiles['141@c.us'];
  p.examplesAt = Date.now() - 8 * 24 * 3600 * 1000;
  myHistory = [{ text: 'fresh', time: 99 }];
  await a.onIncoming(incoming('141@c.us', 'third'));
  await flush();
  assert.equal(profileCalls, 1, 'weekly refresh does not call Claude');
  assert.deepEqual(p.examples.map((e) => e.text), ['fresh']);
});

test('usage tracking prices tokens and resets monthly', () => {
  const data = {};
  const dec = new Date('2026-12-15T00:00:00Z');
  recordUsage(data, 'claude-sonnet-5-5', { input_tokens: 1_000_000, output_tokens: 100_000, cache_read_input_tokens: 1_000_000, cache_creation_input_tokens: 0 }, 'draft', dec);
  assert.ok(Math.abs(data.usage.costUsd - (2 + 1 + 0.1)) < 1e-9);
  recordUsage(data, 'claude-sonnet-5-5', { input_tokens: 10, output_tokens: 10 }, 'draft', new Date('2027-01-02T00:00:00Z'));
  assert.equal(data.usage.month, '2027-01');
  assert.equal(data.usage.calls.draft, 1);
  assert.match(usageSummary({}), /\$0\.00/);
});

test('everyday drafts use the draft model; Regenerate uses the strong model', async () => {
  const { a, store } = setup();
  const { config } = require('../src/config');
  convo = [{ fromMe: false, time: 2, text: 'yo' }];
  await a.onIncoming(incoming('151@c.us', 'yo'));
  await flush();
  assert.equal(draftCalls[0].model, config.draftModel);
  assert.equal(config.draftModel, 'claude-haiku-5-5');
  const d = Object.values(store.data.drafts)[0];
  await a.onCallback('r', d.id);
  assert.equal(draftCalls[1].model, config.model);
});
