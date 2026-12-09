// The core: decides when to draft, builds style profiles, and handles your
// Telegram button taps.
//
// HARD RULE: the only path that sends anything to WhatsApp is send() below,
// and it only runs when you tap a Send button in Telegram.
const { config } = require('./config');
const wa = require('./whatsapp');
const { buildStyleProfile, draftReplies } = require('./claude');
const { sleep, shortId, escapeHtml, rateLimitWait } = require('./util');
const { usageSummary } = require('./usage');

const EXAMPLES_KEPT = 30; // real past messages kept per contact as style examples
const EXAMPLES_REFRESH_MS = 7 * 24 * 3600 * 1000; // refresh examples weekly (free: no Claude call)
const MIN_HISTORY_FOR_OWN_PROFILE = 3;
// Incoming messages that don't get an automatic draft (you can still ask for one).
const NO_AUTO_DRAFT = new Set(['[sticker]', '[deleted message]']);

class Assistant {
  constructor({ store, tg, client }) {
    this.store = store;
    this.tg = tg;
    this.client = client;
    this.ready = false;
    this.startedAt = Math.floor(Date.now() / 1000);
    this.timers = new Map(); // chatId -> debounce timer
    this.lastMsg = new Map(); // chatId -> latest incoming Message (for contact lookup)
    this.busy = new Set(); // chatIds currently being drafted
    this.again = new Set(); // chatIds that got new messages while drafting
    this.botSending = new Set(); // chatIds we are sending to right now
    this.editPrompts = new Map(); // Telegram prompt message id -> draftId
    this.awaitingEdit = null; // draftId of the most recent Edit tap
  }

  get drafts() {
    return this.store.data.drafts;
  }

  pendingDraftsFor(chatId) {
    return Object.values(this.drafts).filter(
      (d) => d.chatId === chatId && ['pending', 'error', 'regenerating'].includes(d.status),
    );
  }

  async closeDrafts(chatId, status) {
    for (const d of this.pendingDraftsFor(chatId)) {
      d.status = status;
      await this.tg.showDraft(d);
      if (d.previewMsgId) await this.tg.showEditPreview(d);
    }
    this.store.save();
  }

  // ---------- WhatsApp events ----------

  async onIncoming(msg) {
    const chatId = msg.from;
    if (msg.fromMe || msg.isStatus || !wa.isOneToOne(chatId)) return;
    if (msg.timestamp < this.startedAt - 60) return; // old backlog after a restart
    if (!wa.simplify(msg)) return; // system notices, calls, etc.
    if (this.store.data.paused || this.store.data.muted[chatId]) return;

    let chat;
    try {
      chat = await msg.getChat();
    } catch {
      return;
    }
    if (chat.isGroup) return;

    // Any draft for this chat is now out of date.
    if (this.pendingDraftsFor(chatId).length) await this.closeDrafts(chatId, 'superseded');

    this.lastMsg.set(chatId, msg);
    clearTimeout(this.timers.get(chatId));
    this.timers.set(
      chatId,
      setTimeout(() => {
        this.timers.delete(chatId);
        this.draftFor(chatId).catch((err) => console.error('[assistant] draft failed:', err));
      }, config.debounceMs),
    );
  }

  // You sent a message yourself (from your phone or WhatsApp desktop).
  async onOwnMessage(msg) {
    const chatId = msg.to;
    if (!msg.fromMe || !wa.isOneToOne(chatId) || this.botSending.has(chatId)) return;
    clearTimeout(this.timers.get(chatId));
    this.timers.delete(chatId);
    if (this.pendingDraftsFor(chatId).length) await this.closeDrafts(chatId, 'answered_on_phone');
  }

  // ---------- Drafting ----------

  async draftFor(chatId) {
    if (this.busy.has(chatId)) {
      this.again.add(chatId);
      return;
    }
    this.busy.add(chatId);
    try {
      const draft = await this.buildDraft(chatId);
      if (draft) {
        this.drafts[draft.id] = draft;
        await this.tg.showDraft(draft);
        this.store.save();
      }
    } catch (err) {
      console.error('[assistant] drafting error:', err);
      const name = this.lastMsg.get(chatId)?._data?.notifyName || chatId.split('@')[0];
      await this.tg
        .send(`❗ Couldn't draft a reply for <b>${escapeHtml(name)}</b>: ${escapeHtml(err.message)}`)
        .catch(() => {});
    } finally {
      this.busy.delete(chatId);
      if (this.again.delete(chatId)) this.draftFor(chatId).catch(() => {});
    }
  }

  // Returns a new draft record, or null if there's nothing to answer.
  async buildDraft(chatId, { avoid = [], existing = null, force = false } = {}) {
    const chat = await this.client.getChatById(chatId);
    const convo = await wa.getConvo(chat, config.convoContextCount);

    // Messages from them since my last message = what needs answering.
    let lastMine = -1;
    convo.forEach((m, i) => {
      if (m.fromMe) lastMine = i;
    });
    const incoming = convo.slice(lastMine + 1).filter((m) => !m.fromMe);
    if (!incoming.length) return null; // I already answered

    let contact = existing
      ? { name: existing.contactName, isSaved: existing.isSaved, number: existing.number }
      : null;
    if (!contact) {
      const msg = this.lastMsg.get(chatId);
      contact = msg ? await wa.getContactInfo(msg, chat) : { name: chat.name, isSaved: false, number: '' };
    }

    const base = {
      id: existing?.id || shortId(),
      chatId,
      contactName: contact.name,
      number: contact.number,
      isSaved: contact.isSaved,
      incoming: incoming.map((m) => m.text),
      rejected: avoid,
      editedText: existing?.editedText || null,
      status: 'pending',
      tgMessageId: existing?.tgMessageId || null,
      previewMsgId: existing?.previewMsgId || null,
      createdAt: existing?.createdAt || Date.now(),
    };

    // Only stickers / deleted messages: don't spend a Claude call unless asked.
    if (!force && incoming.every((m) => NO_AUTO_DRAFT.has(m.text))) {
      return { ...base, isNew: false, options: [], noDraft: true };
    }

    const style = await this.getStyle(chat, chatId, contact.name);
    const isNew = style.isGlobal;
    const count = isNew || !contact.isSaved ? 3 : 1;

    const options = await draftReplies({
      contactName: contact.name,
      isNew,
      isSaved: contact.isSaved,
      profile: style.profile,
      examples: style.examples,
      convo,
      count,
      avoid,
      // Short everyday replies don't need deep thinking. When you hit
      // Regenerate, the first try missed, so think harder.
      effort: avoid.length ? 'medium' : 'low',
      // Everyday drafts use the cheap model; Regenerate uses the strong one.
      model: avoid.length ? config.model : config.draftModel,
    });

    return { ...base, isNew, options, noDraft: false };
  }

  // Per-contact style profile, cached. Falls back to a general profile
  // built from my recent chats when I have (almost) no history with them.
  async getStyle(chat, chatId, name) {
    const now = Date.now();
    const cached = this.store.data.profiles[chatId];
    if (cached && now - cached.builtAt < config.profileMaxAgeMs) {
      // The profile (how you text them) changes slowly; your latest real
      // messages are refreshed weekly for free, without a Claude call.
      if (now - (cached.examplesAt || cached.builtAt) > EXAMPLES_REFRESH_MS) {
        try {
          const recent = await wa.getMyHistory(chat, EXAMPLES_KEPT);
          if (recent.length) cached.examples = recent.slice(-EXAMPLES_KEPT);
          cached.examplesAt = now;
          this.store.save();
        } catch (err) {
          console.warn(`[assistant] could not refresh examples: ${err.message}`);
        }
      }
      return { profile: cached.profile, examples: cached.examples, isGlobal: false };
    }

    const mine = await wa.getMyHistory(chat, config.myHistoryCount);
    if (mine.length >= MIN_HISTORY_FOR_OWN_PROFILE) {
      console.log(`[assistant] building style profile for ${name} from ${mine.length} messages`);
      const profile = await buildStyleProfile({ contactName: name, myMessages: mine, isGlobal: false });
      const examples = mine.slice(-EXAMPLES_KEPT);
      this.store.data.profiles[chatId] = { name, profile, examples, sampleCount: mine.length, builtAt: now, examplesAt: now };
      this.store.save();
      return { profile, examples, isGlobal: false };
    }

    const global = await this.getGlobalStyle();
    return { profile: global.profile, examples: global.examples, isGlobal: true };
  }

  async getGlobalStyle() {
    const g = this.store.data.globalProfile;
    if (g && Date.now() - g.builtAt < config.profileMaxAgeMs) return g;
    console.log('[assistant] building general style profile from recent chats');
    const samples = await wa.getGlobalSamples(this.client);
    if (!samples.length) {
      return { profile: { summary: 'No past messages available. Write short, casual, friendly messages.' }, examples: [] };
    }
    const profile = await buildStyleProfile({ contactName: null, myMessages: samples, isGlobal: true });
    const record = {
      profile,
      examples: samples.slice(-EXAMPLES_KEPT),
      sampleCount: samples.length,
      builtAt: Date.now(),
    };
    this.store.data.globalProfile = record;
    this.store.save();
    return record;
  }

  // ---------- Telegram buttons ----------

  async onCallback(action, draftId, arg) {
    const d = this.drafts[draftId];
    if (!d) return 'This draft has expired.';
    switch (action) {
      case 's':
        return this.send(d, arg);
      case 'e':
        return this.startEdit(d);
      case 'r':
        return this.regenerate(d);
      case 'd':
        return this.regenerate(d);
      case 'k':
        return this.finish(d, 'skipped', 'Skipped');
      case 'm':
        this.store.data.muted[d.chatId] = d.contactName;
        return this.finish(d, 'muted', `Muted ${d.contactName}`);
      case 'x':
        if (d.previewMsgId) await this.tg.deleteMessage(d.previewMsgId);
        d.previewMsgId = null;
        d.editedText = null;
        this.store.save();
        return 'Edit cancelled';
      default:
        return '';
    }
  }

  async finish(d, status, toast) {
    if (!['pending', 'error'].includes(d.status)) return 'This draft is already closed.';
    d.status = status;
    await this.tg.showDraft(d);
    if (d.previewMsgId) await this.tg.deleteMessage(d.previewMsgId);
    d.previewMsgId = null;
    this.store.save();
    return toast;
  }

  async send(d, which) {
    if (!['pending', 'error'].includes(d.status)) return 'This draft is already closed.';
    if (!this.ready) return 'WhatsApp is not connected right now. Try again in a minute.';

    const text = which === 'e' ? d.editedText : d.options[Number(which)]?.text;
    if (!text || !text.trim()) return 'Nothing to send.';

    const wait = rateLimitWait(this.store.data.sendLog, Date.now(), config.maxSendsPerHour, config.minGapMs);
    if (wait > 20000) {
      return `Safety limit reached (${config.maxSendsPerHour}/hour). Try again in ${Math.ceil(wait / 60000)} min.`;
    }

    // Lock the draft synchronously so a double tap can't send twice.
    d.status = 'sending';
    await this.tg.showDraft(d);
    if (wait > 0) await sleep(wait);

    this.botSending.add(d.chatId);
    try {
      await wa.humanSend(this.client, d.chatId, text);
      this.store.data.sendLog.push(Date.now());
      d.status = 'sent';
      d.sentText = text;
      d.sentAt = Date.now();
      console.log(`[assistant] sent reply to ${d.contactName}`);
    } catch (err) {
      console.error('[assistant] send failed:', err);
      d.status = 'error';
      d.error = `Send failed: ${err.message}. Nothing was sent; you can try again.`;
    } finally {
      setTimeout(() => this.botSending.delete(d.chatId), 5000);
    }
    await this.tg.showDraft(d);
    if (d.previewMsgId) await this.tg.showEditPreview(d);
    this.store.save();
    return d.status === 'sent' ? 'Sent ✅' : 'Send failed';
  }

  async startEdit(d) {
    if (!['pending', 'error'].includes(d.status)) return 'This draft is already closed.';
    const promptId = await this.tg.askForEdit(d);
    this.editPrompts.set(promptId, d.id);
    this.awaitingEdit = d.id;
    return 'Reply with your text';
  }

  async regenerate(d) {
    if (!['pending', 'error'].includes(d.status)) return 'This draft is already closed.';
    d.status = 'regenerating';
    await this.tg.showDraft(d);
    try {
      const avoid = [...(d.rejected || []), ...d.options.map((o) => o.text)].slice(-9);
      const fresh = await this.buildDraft(d.chatId, { avoid, existing: d, force: true });
      if (d.status !== 'regenerating') {
        // They sent more messages, or you replied from your phone, while this was
        // being written. Keep that state; don't revive the draft.
        return '';
      }
      if (!fresh) {
        d.status = 'answered_on_phone';
      } else {
        Object.assign(d, fresh);
      }
    } catch (err) {
      d.status = 'error';
      d.error = `Regenerate failed: ${err.message}`;
    }
    await this.tg.showDraft(d);
    this.store.save();
    return '';
  }

  // ---------- Telegram text & commands ----------

  async onText(text, replyToId) {
    const draftId = (replyToId && this.editPrompts.get(replyToId)) || this.awaitingEdit;
    const d = draftId && this.drafts[draftId];
    if (!d || !['pending', 'error'].includes(d.status)) {
      await this.tg.send('To change a draft, tap ✏️ Edit on it first, then reply with your text.');
      return;
    }
    d.editedText = text;
    this.awaitingEdit = null;
    if (d.previewMsgId) {
      await this.tg.deleteMessage(d.previewMsgId);
      d.previewMsgId = null;
    }
    await this.tg.showEditPreview(d);
    this.store.save();
  }

  async onCommand(cmd, args) {
    const data = this.store.data;
    switch (cmd) {
      case 'start':
      case 'help':
        return this.tg.send(
          [
            '<b>WhatsApp reply assistant</b>',
            'Drafts appear here when someone messages you. Nothing is sent until you tap ✅ Send.',
            '',
            '/status - connection and today\'s numbers',
            '/pause - stop drafting (e.g. when you\'re on your phone anyway)',
            '/resume - start drafting again',
            '/muted - list muted contacts and unmute them',
            '/unmute N - unmute contact number N from /muted',
            '/refresh - rebuild all style profiles on next message',
          ].join('\n'),
        );
      case 'status': {
        const pending = Object.values(data.drafts).filter((d) => d.status === 'pending').length;
        const hour = data.sendLog.filter((t) => t > Date.now() - 3600 * 1000).length;
        return this.tg.send(
          [
            `WhatsApp: ${this.ready ? '🟢 connected' : '🔴 not connected'}`,
            `Drafting: ${data.paused ? '⏸ paused' : '▶️ on'}`,
            `Pending drafts: ${pending}`,
            `Sent in the last hour: ${hour}/${config.maxSendsPerHour}`,
            `Style profiles cached: ${Object.keys(data.profiles).length}`,
            usageSummary(data),
            `Drafts: ${escapeHtml(config.draftModel)} · Regenerate & profiles: ${escapeHtml(config.model)}`,
          ].join('\n'),
        );
      }
      case 'pause':
        data.paused = true;
        this.store.save();
        return this.tg.send('⏸ Drafting paused. /resume to turn it back on.');
      case 'resume':
        data.paused = false;
        this.store.save();
        return this.tg.send('▶️ Drafting is on.');
      case 'muted': {
        const list = Object.entries(data.muted);
        if (!list.length) return this.tg.send('No muted contacts.');
        return this.tg.send(
          `Muted contacts:\n${list.map(([, n], i) => `${i + 1}. ${escapeHtml(n)}`).join('\n')}\n\nUse /unmute N`,
        );
      }
      case 'unmute': {
        const list = Object.keys(data.muted);
        const i = Number(args[0]) - 1;
        if (!Number.isInteger(i) || !list[i]) return this.tg.send('Usage: /unmute N (number from /muted)');
        const name = data.muted[list[i]];
        delete data.muted[list[i]];
        this.store.save();
        return this.tg.send(`🔔 Unmuted ${escapeHtml(name)}.`);
      }
      case 'refresh':
        data.profiles = {};
        data.globalProfile = null;
        this.store.save();
        return this.tg.send('Style profiles cleared. They will be rebuilt as messages come in.');
      default:
        return this.tg.send('Unknown command. /help');
    }
  }
}

module.exports = { Assistant };
