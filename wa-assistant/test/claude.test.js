// Checks the real requests sent to the Claude API, using a fake API server.
const test = require('node:test');
const assert = require('node:assert');
const http = require('http');

test('Haiku draft request, and retry on the strong model after a refusal', async () => {
  const seen = [];
  let refuseHaiku = false;
  const server = http.createServer((req, res) => {
    let b = '';
    req.on('data', (c) => (b += c));
    req.on('end', () => {
      const body = JSON.parse(b);
      seen.push({ body, beta: req.headers['anthropic-beta'] });
      res.setHeader('content-type', 'application/json');
      const refused = refuseHaiku && body.model === 'claude-haiku-5-5';
      res.end(
        JSON.stringify({
          id: 'm', type: 'message', role: 'assistant', model: body.model,
          stop_reason: refused ? 'refusal' : 'end_turn',
          stop_details: refused ? { type: 'refusal', category: 'general_harms' } : null,
          content: refused ? [] : [{ type: 'text', text: JSON.stringify({ options: [{ text: 'סבבה', note: '' }] }) }],
          usage: { input_tokens: 100, output_tokens: 10 },
        }),
      );
    });
  });
  await new Promise((r) => server.listen(0, r));
  process.env.ANTHROPIC_BASE_URL = `http://127.0.0.1:${server.address().port}`;
  process.env.ANTHROPIC_API_KEY = 'test';
  const { draftReplies, setUsageRecorder } = require('../src/claude');
  const usage = [];
  setUsageRecorder((model, u, kind) => usage.push({ model, kind }));
  const args = {
    contactName: 'Dana', isNew: false, isSaved: true, profile: { summary: 'x' },
    examples: [{ text: 'אחלה' }], convo: [{ fromMe: false, time: 1, text: 'מה קורה' }], count: 1,
    model: 'claude-haiku-5-5',
  };

  const out = await draftReplies(args);
  assert.equal(out[0].text, 'סבבה');
  const first = seen[0];
  assert.equal(first.body.model, 'claude-haiku-5-5');
  assert.equal(first.body.output_config.effort, 'low');
  assert.equal(first.body.fallbacks, undefined, 'Haiku gets no server-side fallbacks');
  assert.equal(first.body.messages[0].content[0].cache_control.type, 'ephemeral');

  refuseHaiku = true;
  const out2 = await draftReplies(args);
  assert.equal(out2[0].text, 'סבבה');
  assert.deepEqual(seen.slice(1).map((s) => s.body.model), ['claude-haiku-5-5', 'claude-sonnet-5-5']);
  assert.equal(seen[2].body.fallbacks, 'default');
  assert.deepEqual(usage.map((u) => u.model), ['claude-haiku-5-5', 'claude-haiku-5-5', 'claude-sonnet-5-5']);
  server.close();
});
