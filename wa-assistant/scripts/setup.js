// Setup wizard: asks for your keys, checks them, finds your Telegram ID,
// writes .env, and (optionally) installs pm2 so the assistant runs at startup.
// Run with setup.bat (or: node scripts/setup.js)
const fs = require('fs');
const path = require('path');
const readline = require('readline');
const { execSync, spawnSync } = require('child_process');

const root = path.join(__dirname, '..');
const envFile = path.join(root, '.env');
const isWin = process.platform === 'win32';

const rl = readline.createInterface({ input: process.stdin, output: process.stdout });
const ask = (q) => new Promise((r) => rl.question(q, (a) => r(a.trim())));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function readEnv() {
  const env = {};
  const src = fs.existsSync(envFile) ? envFile : path.join(root, '.env.example');
  for (const line of fs.readFileSync(src, 'utf8').split(/\r?\n/)) {
    const m = line.match(/^([A-Z_]+)=(.*)$/);
    if (m) env[m[1]] = m[2];
  }
  return env;
}

function writeEnv(values) {
  const template = fs.readFileSync(path.join(root, '.env.example'), 'utf8');
  const out = template
    .split(/\r?\n/)
    .map((line) => {
      const m = line.match(/^([A-Z_]+)=/);
      return m && values[m[1]] !== undefined ? `${m[1]}=${values[m[1]]}` : line;
    })
    .join('\n');
  fs.writeFileSync(envFile, out, 'utf8');
}

function run(cmd) {
  console.log(`\n> ${cmd}`);
  const r = spawnSync(cmd, { stdio: 'inherit', shell: true, cwd: root });
  return r.status === 0;
}

async function checkAnthropic(key) {
  const Anthropic = require('@anthropic-ai/sdk');
  const client = new Anthropic({ apiKey: key });
  await client.models.list({ limit: 1 }); // free call, just checks the key
}

async function tgCall(token, method, params = {}) {
  const res = await fetch(`https://api.telegram.org/bot${token}/${method}`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(params),
  });
  const data = await res.json();
  if (!data.ok) throw new Error(data.description || 'Telegram error');
  return data.result;
}

async function main() {
  console.log('\n=== WhatsApp Reply Assistant setup ===\n');
  const env = readEnv();

  // 1. Anthropic key
  for (;;) {
    const cur = env.ANTHROPIC_API_KEY;
    const input = await ask(
      cur
        ? 'Anthropic API key (press Enter to keep the current one): '
        : 'Paste your Anthropic API key (from console.anthropic.com > API Keys): ',
    );
    const key = input || cur;
    if (!key) continue;
    try {
      await checkAnthropic(key);
      env.ANTHROPIC_API_KEY = key;
      console.log('  ✔ Anthropic key works.\n');
      break;
    } catch (err) {
      console.log(`  ✖ That key didn't work (${err.message}). Try again.\n`);
      env.ANTHROPIC_API_KEY = '';
    }
  }

  // 2. Telegram bot token
  let bot;
  for (;;) {
    const cur = env.TELEGRAM_BOT_TOKEN;
    const input = await ask(
      cur
        ? 'Telegram bot token (press Enter to keep the current one): '
        : 'Paste your Telegram bot token (from @BotFather > /newbot): ',
    );
    const token = input || cur;
    if (!token) continue;
    try {
      bot = await tgCall(token, 'getMe');
      env.TELEGRAM_BOT_TOKEN = token;
      console.log(`  ✔ Bot found: @${bot.username}\n`);
      break;
    } catch (err) {
      console.log(`  ✖ That token didn't work (${err.message}). Try again.\n`);
      env.TELEGRAM_BOT_TOKEN = '';
    }
  }

  // 3. Telegram owner ID — detected automatically
  if (!env.TELEGRAM_OWNER_ID) {
    console.log(`Now open Telegram on your phone, find @${bot.username}, and send it /start`);
    console.log('Waiting for your message...');
    let offset = 0;
    try {
      const old = await tgCall(env.TELEGRAM_BOT_TOKEN, 'getUpdates', { timeout: 0 });
      if (old.length) offset = old[old.length - 1].update_id + 1;
    } catch {}
    for (;;) {
      const updates = await tgCall(env.TELEGRAM_BOT_TOKEN, 'getUpdates', { offset, timeout: 25 });
      const msg = updates.map((u) => u.message).find((m) => m && m.chat.type === 'private');
      if (updates.length) offset = updates[updates.length - 1].update_id + 1;
      if (msg) {
        const name = [msg.from.first_name, msg.from.last_name].filter(Boolean).join(' ');
        const ok = await ask(`  Got a message from "${name}". Is that you? (Y/n): `);
        if (ok.toLowerCase() === 'n') {
          console.log('  OK, send /start from your own account. Waiting...');
          continue;
        }
        env.TELEGRAM_OWNER_ID = String(msg.from.id);
        await tgCall(env.TELEGRAM_BOT_TOKEN, 'sendMessage', {
          chat_id: msg.chat.id,
          text: '✅ Linked. Only you can control this bot.',
        }).catch(() => {});
        // Mark these updates as read so the assistant doesn't see them again.
        await tgCall(env.TELEGRAM_BOT_TOKEN, 'getUpdates', { offset, timeout: 0 }).catch(() => {});
        console.log(`  ✔ Your Telegram ID: ${env.TELEGRAM_OWNER_ID}\n`);
        break;
      }
    }
  }

  // 4. WhatsApp linking method
  if (!env.WHATSAPP_PHONE_NUMBER) {
    console.log('How do you want to link WhatsApp?');
    console.log('  1) Pairing code sent to Telegram - type it into your phone (easiest)');
    console.log('  2) Scan a QR code on this PC with your phone');
    const choice = await ask('Choose 1 or 2 [1]: ');
    if (choice !== '2') {
      for (;;) {
        const num = (await ask('Your WhatsApp number with country code, e.g. 972501234567: ')).replace(/\D/g, '');
        if (num.length >= 8) {
          env.WHATSAPP_PHONE_NUMBER = num;
          break;
        }
        console.log('  That doesn\'t look like a full number. Include the country code, no leading 0.');
      }
    }
    console.log('');
  }

  writeEnv(env);
  console.log('✔ Saved settings to .env\n');

  // 5. Always-on with pm2
  const always = await ask('Run it in the background and start it automatically with Windows? (Y/n): ');
  rl.close();
  if (always.toLowerCase() === 'n') {
    console.log('\nDone. Double-click start.bat whenever you want to run it.');
    return;
  }

  const ok =
    run('npm install -g pm2 pm2-windows-startup') &&
    (!isWin || run('pm2-startup install')) &&
    run('pm2 delete wa-assistant >nul 2>&1 || exit 0') &&
    run('pm2 start ecosystem.config.js') &&
    run('pm2 save');
  if (!ok) {
    console.log('\n✖ Setting up pm2 failed. You can still double-click start.bat to run the assistant.');
    return;
  }

  console.log('\n✔ The assistant is running in the background.\n');
  if (env.WHATSAPP_PHONE_NUMBER) {
    console.log('Check Telegram: the bot will send you a pairing code in a few seconds.');
    console.log('On your phone: WhatsApp > Settings > Linked Devices > Link a Device >');
    console.log('"Link with phone number instead", then type the code.');
  } else {
    const qr = path.join(root, 'data', 'qr.png');
    console.log('Waiting for the QR code...');
    for (let i = 0; i < 90 && !fs.existsSync(qr); i++) await sleep(1000);
    if (fs.existsSync(qr)) {
      if (isWin) execSync(`start "" "${qr}"`, { shell: true });
      console.log(`Scan the QR code that just opened (${qr}) with:`);
      console.log('WhatsApp > Settings > Linked Devices > Link a Device');
    } else {
      console.log('No QR code yet. Run "pm2 logs wa-assistant" to see what is happening.');
    }
  }
  console.log('\nWhen Telegram says "WhatsApp connected", you are done.');
  console.log('Tip: set Windows to never sleep (Settings > System > Power) so it keeps running.');
}

main().catch((err) => {
  console.error(`\n✖ Setup failed: ${err.message}`);
  process.exit(1);
});
