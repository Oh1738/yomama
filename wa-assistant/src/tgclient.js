// Minimal Telegram Bot API client using Node's built-in fetch.
// Replaces node-telegram-bot-api, whose dependencies (the abandoned
// `request` package and friends) carry known vulnerabilities.
const { EventEmitter } = require('events');

class TelegramClient extends EventEmitter {
  constructor(token, { baseUrl = 'https://api.telegram.org' } = {}) {
    super();
    this.url = `${baseUrl}/bot${token}`;
    this.offset = 0;
    this.polling = false;
  }

  async call(method, params = {}, { signal } = {}) {
    const res = await fetch(`${this.url}/${method}`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(params),
      signal,
    });
    let data;
    try {
      data = await res.json();
    } catch {
      throw new Error(`Telegram ${method}: HTTP ${res.status}`);
    }
    if (!data.ok) {
      const err = new Error(`Telegram ${method}: ${data.description || `HTTP ${res.status}`}`);
      err.code = data.error_code;
      throw err;
    }
    return data.result;
  }

  startPolling() {
    if (this.polling) return;
    this.polling = true;
    this.controller = new AbortController();
    this.loop();
  }

  stopPolling() {
    this.polling = false;
    this.controller?.abort();
  }

  async loop() {
    while (this.polling) {
      try {
        const updates = await this.call(
          'getUpdates',
          { offset: this.offset, timeout: 30, allowed_updates: ['message', 'callback_query'] },
          { signal: AbortSignal.any([this.controller.signal, AbortSignal.timeout(40000)]) },
        );
        for (const u of updates) {
          this.offset = u.update_id + 1;
          if (u.message) this.emit('message', u.message);
          if (u.callback_query) this.emit('callback_query', u.callback_query);
        }
      } catch (err) {
        if (!this.polling) break;
        if (err.name !== 'TimeoutError') this.emit('polling_error', err);
        await new Promise((r) => setTimeout(r, err.code === 409 ? 15000 : 5000));
      }
    }
  }

  sendMessage(chatId, text, extra = {}) {
    return this.call('sendMessage', { chat_id: chatId, text, ...extra });
  }

  editMessageText(text, extra = {}) {
    return this.call('editMessageText', { text, ...extra });
  }

  answerCallbackQuery(id, extra = {}) {
    return this.call('answerCallbackQuery', { callback_query_id: id, ...extra });
  }

  deleteMessage(chatId, messageId) {
    return this.call('deleteMessage', { chat_id: chatId, message_id: messageId });
  }
}

module.exports = { TelegramClient };
