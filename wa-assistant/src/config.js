const path = require('path');
const fs = require('fs');

require('dotenv').config({ path: path.join(__dirname, '..', '.env'), quiet: true });

function num(name, fallback) {
  const raw = process.env[name];
  if (raw === undefined || raw.trim() === '') return fallback;
  const n = Number(raw);
  if (!Number.isFinite(n)) throw new Error(`${name} in .env must be a number (got "${raw}")`);
  return n;
}

function str(name, fallback = '') {
  const raw = process.env[name];
  return raw === undefined || raw.trim() === '' ? fallback : raw.trim();
}

function findBrowser() {
  const configured = str('CHROME_PATH');
  if (configured) return configured;
  if (process.platform !== 'win32') return undefined;
  const candidates = [
    `${process.env['PROGRAMFILES'] || 'C:\\Program Files'}\\Google\\Chrome\\Application\\chrome.exe`,
    `${process.env['PROGRAMFILES(X86)'] || 'C:\\Program Files (x86)'}\\Google\\Chrome\\Application\\chrome.exe`,
    `${process.env['LOCALAPPDATA'] || ''}\\Google\\Chrome\\Application\\chrome.exe`,
    `${process.env['PROGRAMFILES(X86)'] || 'C:\\Program Files (x86)'}\\Microsoft\\Edge\\Application\\msedge.exe`,
    `${process.env['PROGRAMFILES'] || 'C:\\Program Files'}\\Microsoft\\Edge\\Application\\msedge.exe`,
  ];
  return candidates.find((p) => {
    try {
      return fs.existsSync(p);
    } catch {
      return false;
    }
  });
}

const ownerRaw = str('TELEGRAM_OWNER_ID');

const config = {
  dataDir: path.join(__dirname, '..', 'data'),
  anthropicKey: str('ANTHROPIC_API_KEY'),
  // Strong model: style profiles, Regenerate, and backup if the draft model declines.
  model: str('CLAUDE_MODEL', 'claude-sonnet-5-5'),
  // Cheap model for everyday first drafts.
  draftModel: str('DRAFT_MODEL', 'claude-haiku-5-5'),
  telegramToken: str('TELEGRAM_BOT_TOKEN'),
  ownerId: ownerRaw ? Number(ownerRaw) : null,
  phoneNumber: str('WHATSAPP_PHONE_NUMBER').replace(/\D/g, ''),
  debounceMs: num('DEBOUNCE_SECONDS', 25) * 1000,
  maxSendsPerHour: num('MAX_SENDS_PER_HOUR', 30),
  minGapMs: num('MIN_SECONDS_BETWEEN_SENDS', 8) * 1000,
  profileMaxAgeMs: num('PROFILE_REBUILD_DAYS', 60) * 24 * 3600 * 1000,
  myHistoryCount: num('MY_HISTORY_COUNT', 200),
  convoContextCount: num('CONVO_CONTEXT_COUNT', 20),
  browserPath: findBrowser(),
};

function validate() {
  const missing = [];
  if (!config.anthropicKey) missing.push('ANTHROPIC_API_KEY');
  if (!config.telegramToken) missing.push('TELEGRAM_BOT_TOKEN');
  if (missing.length) {
    throw new Error(
      `Missing in .env: ${missing.join(', ')}. Copy .env.example to .env and fill it in (see README.md).`,
    );
  }
  if (process.platform === 'win32' && !config.browserPath) {
    throw new Error(
      'Could not find Chrome or Microsoft Edge. Install Chrome (google.com/chrome), or set CHROME_PATH in .env to your browser\'s .exe.',
    );
  }
  if (ownerRaw && !Number.isInteger(config.ownerId)) {
    throw new Error('TELEGRAM_OWNER_ID must be your numeric Telegram user ID.');
  }
}

module.exports = { config, validate };
