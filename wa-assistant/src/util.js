const crypto = require('crypto');

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const randInt = (min, max) => Math.floor(min + Math.random() * (max - min + 1));

const shortId = () => crypto.randomBytes(5).toString('hex');

function escapeHtml(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

function truncate(s, max) {
  s = String(s ?? '');
  return s.length <= max ? s : `${s.slice(0, max - 1)}…`;
}

// How long "typing…" shows before a message goes out: roughly human
// thumb-typing speed, clamped so short replies still take a moment and
// long ones don't hang forever.
function typingDelayMs(text) {
  const charsPerSec = 4 + Math.random() * 3; // 4–7 chars/s
  const ms = (String(text).length / charsPerSec) * 1000;
  return Math.round(Math.min(Math.max(ms, 2500), 11000) + randInt(0, 1500));
}

// Rate-limit check. Returns 0 if a send is allowed now, otherwise how many
// ms until it would be.
function rateLimitWait(sendLog, now, maxPerHour, minGapMs) {
  const recent = sendLog.filter((t) => t > now - 3600 * 1000).sort((a, b) => a - b);
  let wait = 0;
  if (recent.length >= maxPerHour) {
    wait = Math.max(wait, recent[recent.length - maxPerHour] + 3600 * 1000 - now);
  }
  const last = recent[recent.length - 1];
  if (last !== undefined && now - last < minGapMs) {
    wait = Math.max(wait, last + minGapMs - now);
  }
  return wait;
}

module.exports = { sleep, randInt, shortId, escapeHtml, truncate, typingDelayMs, rateLimitWait };
