// Telegram side: the bot that shows drafts and the buttons you tap.
// Only TELEGRAM_OWNER_ID can use it; everyone else is ignored.
const { TelegramClient } = require('./tgclient');
const { config } = require('./config');
const { escapeHtml, truncate } = require('./util');

const STATUS_FOOTER = {
  sending: '⏳ <b>Sending…</b> (opening chat, typing)',
  regenerating: '🔄 <b>Writing new drafts…</b>',
  skipped: '⏭ <b>Skipped.</b> Their messages stay unread.',
  muted: '🔕 <b>Contact muted.</b> No more drafts for them (/muted to undo).',
  superseded: '↪️ <b>They sent more messages.</b> A new draft is on its way.',
  answered_on_phone: '📱 <b>You replied from your phone.</b> Draft closed.',
};

function renderCard(d) {
  const lines = [];
  const tag = d.isNew || !d.isSaved ? ' · 🆕 <i>new / unsaved</i>' : '';
  const num = d.number ? ` · +${escapeHtml(d.number)}` : '';
  lines.push(`💬 <b>${escapeHtml(d.contactName)}</b>${num}${tag}`);

  const incoming = d.incoming.slice(-5).map((t) => escapeHtml(truncate(t, 300)));
  lines.push(`<blockquote>${incoming.join('\n')}</blockquote>`);

  if (d.noDraft && d.status !== 'sent') {
    lines.push('<i>No draft written for a sticker / deleted message (saves a Claude call).</i>');
    if (STATUS_FOOTER[d.status]) lines.push(STATUS_FOOTER[d.status]);
  } else if (d.status === 'sent') {
    lines.push(`✅ <b>Sent:</b>\n${escapeHtml(d.sentText)}`);
  } else {
    d.options.forEach((o, i) => {
      const label = d.options.length > 1 ? `<b>Option ${i + 1}</b>\n` : '<b>Draft</b>\n';
      const note = o.note ? `\n<i>⚠️ ${escapeHtml(o.note)}</i>` : '';
      lines.push(`${label}${escapeHtml(o.text)}${note}`);
    });
    if (d.status === 'error') lines.push(`❗ ${escapeHtml(d.error || 'Something went wrong.')}`);
    if (STATUS_FOOTER[d.status]) lines.push(STATUS_FOOTER[d.status]);
  }

  let text = lines.join('\n\n');
  if (text.length > 4000) text = `${text.slice(0, 3990)}…`;

  const buttons = [];
  if ((d.status === 'pending' || d.status === 'error') && d.noDraft) {
    buttons.push([
      { text: '✍️ Write a draft', callback_data: `d:${d.id}` },
      { text: '✏️ Write my own', callback_data: `e:${d.id}` },
    ]);
    buttons.push([
      { text: '⏭ Skip', callback_data: `k:${d.id}` },
      { text: '🔕 Mute', callback_data: `m:${d.id}` },
    ]);
  } else if (d.status === 'pending' || d.status === 'error') {
    if (d.options.length > 1) {
      buttons.push(d.options.map((_, i) => ({ text: `✅ Send ${i + 1}`, callback_data: `s:${d.id}:${i}` })));
      buttons.push([
        { text: '✏️ Edit', callback_data: `e:${d.id}` },
        { text: '🔄 Regenerate', callback_data: `r:${d.id}` },
        { text: '⏭ Skip', callback_data: `k:${d.id}` },
      ]);
    } else {
      buttons.push([
        { text: '✅ Send', callback_data: `s:${d.id}:0` },
        { text: '✏️ Edit', callback_data: `e:${d.id}` },
      ]);
      buttons.push([
        { text: '🔄 Regenerate', callback_data: `r:${d.id}` },
        { text: '⏭ Skip', callback_data: `k:${d.id}` },
      ]);
    }
    buttons.push([{ text: '🔕 Mute this contact', callback_data: `m:${d.id}` }]);
  }
  return { text, reply_markup: { inline_keyboard: buttons } };
}

function renderEditPreview(d) {
  const text = [
    `✏️ <b>Your version for ${escapeHtml(d.contactName)}:</b>`,
    escapeHtml(d.editedText),
    d.status === 'sent' ? '✅ <b>Sent.</b>' : 'Tap Send to send exactly this.',
  ].join('\n\n');
  const buttons =
    d.status === 'pending' || d.status === 'error'
      ? [
          [
            { text: '✅ Send this', callback_data: `s:${d.id}:e` },
            { text: '✏️ Edit again', callback_data: `e:${d.id}` },
          ],
          [{ text: '✖️ Cancel', callback_data: `x:${d.id}` }],
        ]
      : [];
  return { text, reply_markup: { inline_keyboard: buttons } };
}

class TelegramUI {
  constructor() {
    this.bot = new TelegramClient(config.telegramToken);
    this.bot.on('polling_error', (err) => {
      if (err.code === 409) {
        console.error('[tg] Another copy of this bot is running. Close it (pm2 stop / other windows).');
      } else {
        console.error(`[tg] polling error: ${err.message}`);
      }
    });
    this.bot.startPolling();
  }

  isOwner(from) {
    return config.ownerId !== null && from && from.id === config.ownerId;
  }

  // Setup helper: until TELEGRAM_OWNER_ID is set, tell whoever messages the
  // bot their ID and do nothing else.
  enableSetupMode() {
    this.bot.on('message', (m) => {
      this.bot
        .sendMessage(
          m.chat.id,
          `Your Telegram user ID is <code>${m.from.id}</code>.\n\nPut <code>TELEGRAM_OWNER_ID=${m.from.id}</code> in the .env file and restart the assistant.`,
          { parse_mode: 'HTML' },
        )
        .catch(() => {});
    });
  }

  // handlers: { onCallback(action, draftId, arg), onText(text, replyToId), onCommand(cmd, args) }
  listen(handlers) {
    this.bot.on('callback_query', async (q) => {
      if (!this.isOwner(q.from)) {
        this.bot.answerCallbackQuery(q.id).catch(() => {});
        return;
      }
      const [action, draftId, arg] = String(q.data || '').split(':');
      let reply = '';
      try {
        reply = (await handlers.onCallback(action, draftId, arg)) || '';
      } catch (err) {
        console.error('[tg] button handler failed:', err);
        reply = `Error: ${err.message}`;
      }
      this.bot.answerCallbackQuery(q.id, { text: truncate(reply, 190) }).catch(() => {});
    });

    this.bot.on('message', async (m) => {
      if (!this.isOwner(m.from) || m.chat.type !== 'private' || typeof m.text !== 'string') return;
      try {
        if (m.text.startsWith('/')) {
          const [cmd, ...args] = m.text.slice(1).split(/\s+/);
          await handlers.onCommand(cmd.split('@')[0].toLowerCase(), args);
        } else {
          await handlers.onText(m.text, m.reply_to_message?.message_id);
        }
      } catch (err) {
        console.error('[tg] message handler failed:', err);
        this.send(`❗ ${escapeHtml(err.message)}`).catch(() => {});
      }
    });
  }

  send(html, extra = {}) {
    return this.bot.sendMessage(config.ownerId, html, {
      parse_mode: 'HTML',
      disable_web_page_preview: true,
      ...extra,
    });
  }

  async edit(messageId, { text, reply_markup }) {
    try {
      await this.bot.editMessageText(text, {
        chat_id: config.ownerId,
        message_id: messageId,
        parse_mode: 'HTML',
        disable_web_page_preview: true,
        reply_markup,
      });
    } catch (err) {
      if (!/message is not modified/i.test(err.message)) {
        console.warn(`[tg] could not update message: ${err.message}`);
      }
    }
  }

  async showDraft(d) {
    const card = renderCard(d);
    if (d.tgMessageId) {
      await this.edit(d.tgMessageId, card);
    } else {
      const sent = await this.send(card.text, { reply_markup: card.reply_markup });
      d.tgMessageId = sent.message_id;
    }
  }

  async showEditPreview(d) {
    const card = renderEditPreview(d);
    if (d.previewMsgId) {
      await this.edit(d.previewMsgId, card);
    } else {
      const sent = await this.send(card.text, { reply_markup: card.reply_markup });
      d.previewMsgId = sent.message_id;
    }
  }

  async askForEdit(d) {
    const copyable = d.options
      .map((o, i) => `${d.options.length > 1 ? `${i + 1}. ` : ''}<code>${escapeHtml(o.text)}</code>`)
      .join('\n\n');
    const intro = `✏️ Reply to this message with the text to send to <b>${escapeHtml(d.contactName)}</b>.`;
    const sent = await this.send(
      d.options.length ? `${intro}\nTap a draft below to copy it, then change it:\n\n${copyable}` : intro,
      { reply_markup: { force_reply: true, input_field_placeholder: 'Your reply…' } },
    );
    return sent.message_id;
  }

  deleteMessage(messageId) {
    return this.bot.deleteMessage(config.ownerId, messageId).catch(() => {});
  }
}

module.exports = { TelegramUI, renderCard, renderEditPreview };
