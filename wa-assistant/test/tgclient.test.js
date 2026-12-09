// Tests the built-in Telegram client against a fake Telegram API server.
const test = require('node:test');
const assert = require('node:assert');
const http = require('http');
const { TelegramClient } = require('../src/tgclient');

function fakeTelegram() {
  const calls = [];
  let served = false;
  const server = http.createServer((req, res) => {
    let body = '';
    req.on('data', (c) => (body += c));
    req.on('end', () => {
      const method = req.url.split('/').pop();
      const params = JSON.parse(body || '{}');
      calls.push({ path: req.url, method, params });
      res.setHeader('content-type', 'application/json');
      if (method === 'getUpdates') {
        if (!served) {
          served = true;
          return res.end(
            JSON.stringify({
              ok: true,
              result: [
                { update_id: 10, message: { message_id: 1, text: 'hi', from: { id: 42 }, chat: { id: 42, type: 'private' } } },
                { update_id: 11, callback_query: { id: 'cb1', data: 's:abc:0', from: { id: 42 } } },
              ],
            }),
          );
        }
        return setTimeout(() => res.end(JSON.stringify({ ok: true, result: [] })), 50);
      }
      if (method === 'editMessageText') {
        return res.end(JSON.stringify({ ok: false, error_code: 400, description: 'Bad Request: message is not modified' }));
      }
      res.end(JSON.stringify({ ok: true, result: { message_id: 77 } }));
    });
  });
  return new Promise((resolve) => server.listen(0, () => resolve({ server, calls, port: server.address().port })));
}

test('telegram client: polling, sending, and errors', async () => {
  const { server, calls, port } = await fakeTelegram();
  const tg = new TelegramClient('TOKEN', { baseUrl: `http://127.0.0.1:${port}` });
  const got = { message: null, callback: null };
  const both = new Promise((resolve) => {
    tg.on('message', (m) => {
      got.message = m;
      if (got.callback) resolve();
    });
    tg.on('callback_query', (q) => {
      got.callback = q;
      if (got.message) resolve();
    });
  });
  tg.startPolling();
  await both;
  assert.equal(got.message.text, 'hi');
  assert.equal(got.callback.data, 's:abc:0');

  const sent = await tg.sendMessage(42, '<b>x</b>', { parse_mode: 'HTML' });
  assert.equal(sent.message_id, 77);
  const sendCall = calls.find((c) => c.method === 'sendMessage');
  assert.equal(sendCall.path, '/botTOKEN/sendMessage');
  assert.deepEqual(sendCall.params, { chat_id: 42, text: '<b>x</b>', parse_mode: 'HTML' });

  await assert.rejects(tg.editMessageText('t', { chat_id: 42, message_id: 1 }), /message is not modified/);

  await new Promise((r) => setTimeout(r, 100));
  const polls = calls.filter((c) => c.method === 'getUpdates');
  assert.ok(polls.length >= 2);
  assert.equal(polls[1].params.offset, 12, 'acknowledges processed updates');

  tg.stopPolling();
  server.close();
});
