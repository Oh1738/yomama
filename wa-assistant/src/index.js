// Entry point: starts Telegram, then WhatsApp, and connects them.
const fs = require('fs');
const path = require('path');
const qrcodeTerminal = require('qrcode-terminal');
const QRCode = require('qrcode');
const { config, validate } = require('./config');
const { Store } = require('./store');
const { TelegramUI } = require('./telegram');
const { Assistant } = require('./assistant');
const wa = require('./whatsapp');
const { setUsageRecorder } = require('./claude');
const { recordUsage } = require('./usage');

async function main() {
  validate();
  const tg = new TelegramUI();

  if (config.ownerId === null) {
    tg.enableSetupMode();
    console.log('\nTELEGRAM_OWNER_ID is not set yet.');
    console.log('Open Telegram, send /start to your bot, and it will reply with your ID.');
    console.log('Put it in .env as TELEGRAM_OWNER_ID=... and start again.\n');
    return;
  }

  const store = new Store(config.dataDir);
  const client = wa.createClient();
  const assistant = new Assistant({ store, tg, client });
  setUsageRecorder((model, usage, kind) => {
    recordUsage(store.data, model, usage, kind);
    store.save();
  });
  tg.listen({
    onCallback: (a, id, arg) => assistant.onCallback(a, id, arg),
    onText: (text, replyTo) => assistant.onText(text, replyTo),
    onCommand: (cmd, args) => assistant.onCommand(cmd, args),
  });

  const qrFile = path.join(config.dataDir, 'qr.png');
  let qrNotified = false;

  client.on('qr', async (qr) => {
    console.log('\nScan this QR code with WhatsApp on your phone:');
    console.log('Settings > Linked devices > Link a device\n');
    qrcodeTerminal.generate(qr, { small: true });
    await QRCode.toFile(qrFile, qr, { width: 400 }).catch(() => {});
    console.log(`(The same QR code is saved as ${qrFile})\n`);
    if (!qrNotified) {
      qrNotified = true;
      tg.send('📷 WhatsApp needs to be linked. Scan the QR code shown on your PC (or open data\\qr.png).').catch(() => {});
    }
  });

  client.on('code', (code) => {
    console.log(`\nWhatsApp pairing code: ${code}`);
    console.log('On your phone: Settings > Linked devices > Link a device > Link with phone number instead\n');
    tg.send(
      `🔗 WhatsApp pairing code: <code>${code}</code>\n\nOn your phone: Settings → Linked devices → Link a device → <i>Link with phone number instead</i>, then enter this code.`,
    ).catch(() => {});
  });

  client.on('authenticated', () => console.log('[wa] authenticated'));
  client.on('auth_failure', (m) => {
    console.error('[wa] authentication failed:', m);
    tg.send('❗ WhatsApp login failed. Delete the data\\wwebjs_auth folder and start again to re-link.').catch(() => {});
  });

  client.on('ready', async () => {
    assistant.ready = true;
    qrNotified = false;
    fs.rm(qrFile, { force: true }, () => {});
    console.log('[wa] ready');
    await client.sendPresenceUnavailable().catch(() => {});
    tg.send('✅ WhatsApp connected. Drafts will show up here.').catch(() => {});
  });

  client.on('disconnected', async (reason) => {
    assistant.ready = false;
    console.error('[wa] disconnected:', reason);
    await tg
      .send(`⚠️ WhatsApp disconnected (${reason}). Restarting… If it was logged out, you'll need to link again.`)
      .catch(() => {});
    // Let pm2 (or start.bat) restart us cleanly.
    setTimeout(() => process.exit(1), 3000);
  });

  client.on('message', (msg) => {
    assistant.onIncoming(msg).catch((err) => console.error('[wa] incoming handler failed:', err));
  });
  client.on('message_create', (msg) => {
    if (msg.fromMe) assistant.onOwnMessage(msg).catch((err) => console.error('[wa] own-message handler failed:', err));
  });

  // WhatsApp Web keeps you "online" while it's open. Keep flipping back to
  // offline so you don't look online 24/7.
  setInterval(() => {
    if (assistant.ready) client.sendPresenceUnavailable().catch(() => {});
  }, 10 * 60 * 1000);

  const shutdown = async () => {
    console.log('Shutting down…');
    store.save();
    try {
      await client.destroy();
    } catch {}
    process.exit(0);
  };
  process.on('SIGINT', shutdown);
  process.on('SIGTERM', shutdown);

  console.log('Starting WhatsApp (first start can take a minute)…');
  if (config.browserPath) console.log(`Using browser: ${config.browserPath}`);
  await client.initialize();
}

process.on('unhandledRejection', (err) => console.error('[unhandled]', err));

main().catch((err) => {
  console.error(`\n❌ ${err.message}\n`);
  process.exit(1);
});
