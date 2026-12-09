// Tracks real Claude spending from the token counts in each API response.
// Prices in USD per million tokens (Claude API list prices).
const PRICES = {
  'claude-sonnet-5-5': { input: 2, output: 10, cacheRead: 0.1, cacheWrite: 2.5 },
  'claude-opus-5-5': { input: 4, output: 20, cacheRead: 0.2, cacheWrite: 5 },
  'claude-haiku-5-5': { input: 0.1, output: 0.5, cacheRead: 0.01, cacheWrite: 0.125 },
};

function monthKey(date = new Date()) {
  return date.toISOString().slice(0, 7); // e.g. "2026-12"
}

function emptyMonth(month) {
  return { month, calls: {}, inputTokens: 0, outputTokens: 0, cacheReadTokens: 0, cacheWriteTokens: 0, costUsd: 0, priced: true };
}

// Adds one API response's usage to data.usage (resets at the start of each month).
function recordUsage(data, model, usage, kind, now = new Date()) {
  const month = monthKey(now);
  if (!data.usage || data.usage.month !== month) data.usage = emptyMonth(month);
  const u = data.usage;
  const input = usage?.input_tokens || 0;
  const output = usage?.output_tokens || 0;
  const cacheRead = usage?.cache_read_input_tokens || 0;
  const cacheWrite = usage?.cache_creation_input_tokens || 0;
  u.calls[kind] = (u.calls[kind] || 0) + 1;
  u.inputTokens += input;
  u.outputTokens += output;
  u.cacheReadTokens += cacheRead;
  u.cacheWriteTokens += cacheWrite;
  const p = PRICES[model];
  if (p) {
    u.costUsd += (input * p.input + output * p.output + cacheRead * p.cacheRead + cacheWrite * p.cacheWrite) / 1e6;
  } else {
    u.priced = false;
  }
  return u;
}

function usageSummary(data) {
  const u = data.usage;
  if (!u || u.month !== monthKey()) return 'This month: $0.00 (no Claude calls yet)';
  const calls = Object.entries(u.calls)
    .map(([k, n]) => `${n} ${k}${n === 1 ? '' : 's'}`)
    .join(', ');
  const amount = `$${u.costUsd.toFixed(u.costUsd < 1 ? 3 : 2)}`;
  const cost = u.priced ? amount : `${amount}+ (some calls on an unpriced model)`;
  return `This month: ${cost} (${calls})`;
}

module.exports = { PRICES, recordUsage, usageSummary, monthKey };
