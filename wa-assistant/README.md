# WhatsApp Reply Assistant

When someone messages you on WhatsApp, this assistant writes a reply in **your** style and sends it to your Telegram. You tap **Send**, **Edit**, **Regenerate** or **Skip**.

> **Hard rule: nothing is sent to WhatsApp until you tap ✅ Send in Telegram.** The code has exactly one send path, it only runs from that button, and tests check it.

## How it works

1. A contact messages you in a 1:1 chat. Groups, status updates, channels and your own messages are ignored.
2. It waits 25 seconds, so if they send several messages in a row you get one draft that answers all of them.
3. It reads your last ~200 sent messages to that contact and builds a **style profile**: your length, slang, Hebrew/English mix, emoji and formality. The profile is cached in `data/store.json` and rebuilt every 60 days. Your most recent real messages, which it also uses as examples, are refreshed weekly without a Claude call.
4. Claude drafts a reply using that profile, your real past messages, and the last 20 messages of the conversation. Everyday drafts come from **Claude Haiku**, the small, cheap model. When you tap Regenerate, the next draft comes from **Claude Sonnet**, the stronger one. Sonnet also builds the style profiles.
5. **New conversation or unsaved number:** you get **3 different options**. These use a general style profile built from your recent chats.
6. The draft arrives in Telegram with buttons:
   - **✅ Send**: opens the chat, shows "typing…" for a realistic time, then sends.
   - **✏️ Edit**: reply in Telegram with your own text. You get a preview with **✅ Send this**, so your edit also needs a tap before it goes out.
   - **🔄 Regenerate**: writes a clearly different draft.
   - **⏭ Skip**: closes the draft. Their messages stay unread.
   - **🔕 Mute this contact**: no more drafts for this person.
7. If you answer from your phone instead, the draft closes itself.

### Keeping your account safe

whatsapp-web.js is an **unofficial** WhatsApp Web client. WhatsApp's terms don't allow automation, and in rare cases accounts get banned. The risk is low here because the assistant only replies, and you approve every message. To keep it that way, it:

- never starts a conversation and has no bulk features;
- leaves messages unread until you tap Send, so blue ticks appear right before your reply, like a person opening the chat;
- shows "typing…" for 2.5–12 seconds depending on message length;
- sets you back to "offline" after sending, so you don't look online 24/7;
- limits sends to 30 per hour, with at least 8 seconds between them;
- reads your chat history only when it builds a profile (about once a week per contact);
- uses your installed Chrome/Edge with a saved login, so you link it once.

Turn on WhatsApp chat backup on your phone anyway: **Settings → Chats → Chat Backup**.

### Privacy

To learn your style, your past messages with each contact are sent to Anthropic's API, along with the current conversation. Drafts and incoming messages also pass through Telegram, whose bot chats are **not** end-to-end encrypted. Everything else stays on your PC, in the `data` folder.

---

## Quick setup (recommended)

You only need to do three things yourself: get two keys, then answer the wizard's questions.

1. **Get an Anthropic API key:** go to <https://console.anthropic.com>, add some credit under **Billing** ($5 lasts a long time), then **API Keys → Create Key**. Copy the key.
2. **Create a Telegram bot:** in Telegram, open **@BotFather**, send `/newbot`, and pick a name and a username ending in `bot`. Copy the token it gives you.
3. **Download this project** from GitHub (**Code → Download ZIP**), unzip it, open the `wa-assistant` folder, and **double-click `setup.bat`**.

The wizard will:
- install Node.js if you don't have it (then asks you to run `setup.bat` again);
- install everything the assistant needs;
- ask for your two keys and check that they work;
- tell you to send `/start` to your bot, and pick up your Telegram ID automatically;
- ask for your WhatsApp number, so the bot can send you a **pairing code** in Telegram (no QR scanning needed);
- set the assistant to run in the background and start with Windows.

Then on your phone: **WhatsApp → Settings → Linked Devices → Link a Device → Link with phone number instead**, and type the code from Telegram. When Telegram says **"✅ WhatsApp connected"**, you're done.

Finally, stop your PC from sleeping: **Settings → System → Power → Sleep: Never** when plugged in.

The manual steps below do the same thing by hand, if you prefer that or the wizard fails.

## Manual setup (Windows, step by step)

### 1. Install Node.js

1. Go to <https://nodejs.org> and download the **LTS** version (22 or newer).
2. Run the installer and keep clicking Next. The defaults are fine.
3. Open **Command Prompt**: press the Windows key, type `cmd`, press Enter.
4. Check it worked:
   ```bash
   node -v
   ```
   You should see something like `v22.x.x`.

### 2. Get the code

If you use Git, clone this repository. Otherwise, download it from GitHub (**Code → Download ZIP**) and unzip it, for example to `C:\wa-assistant-repo`.

In Command Prompt, go to the `wa-assistant` folder:

```bash
cd C:\wa-assistant-repo\wa-assistant
```

### 3. Install the dependencies

```bash
npm install
```

This takes a minute or two. It doesn't download a browser: the assistant uses the Chrome or Edge already on your PC.

### 4. Get an Anthropic API key

1. Go to <https://console.anthropic.com> and sign up or log in.
2. Under **Billing**, add some credit. $5 lasts a long time for personal use.
3. Under **API Keys**, click **Create Key** and copy the key. It starts with `sk-ant-`.

### 5. Create your Telegram bot

1. In Telegram, search for **@BotFather** (it has a blue check) and open it.
2. Send `/newbot`. Pick a display name, then a username ending in `bot`, for example `orel_reply_bot`.
3. BotFather replies with a **token** like `123456789:AA...`. Copy it.

### 6. Fill in the `.env` file

```bash
copy .env.example .env
notepad .env
```

Fill in:

```
ANTHROPIC_API_KEY=sk-ant-...your key...
TELEGRAM_BOT_TOKEN=123456789:AA...your token...
```

Leave `TELEGRAM_OWNER_ID` empty for now. Save and close Notepad.

Never share `.env` and never commit it. It is already in `.gitignore`.

### 7. Find your Telegram user ID

```bash
npm start
```

Open your bot in Telegram and send `/start`. It replies with **your user ID**. Put it in `.env`:

```
TELEGRAM_OWNER_ID=123456789
```

Then stop the assistant with **Ctrl+C** in Command Prompt.

From now on the bot ignores everyone except you.

### 8. Link WhatsApp (one time)

```bash
npm start
```

A QR code appears in the window. It is also saved as `data\qr.png`. On your iPhone:

**WhatsApp → Settings → Linked Devices → Link a Device**, then scan it.

> **Prefer not to scan?** Put your number in `.env` as `WHATSAPP_PHONE_NUMBER=972501234567`, using digits only with the country code. The bot then sends you an 8-character **pairing code** in Telegram. On your phone, choose **Link a Device → Link with phone number instead** and type in the code.

When Telegram says **"✅ WhatsApp connected"**, you're done. The login is saved in `data\wwebjs_auth`, so you won't need to scan again.

Test it: ask a friend to message you. About 25 seconds after their last message, a draft appears in Telegram.

### 9. Keep it always on (pm2)

pm2 keeps the assistant running, restarts it if it crashes, and starts it when Windows starts.

First stop `npm start` with **Ctrl+C**. Then run these one at a time:

```bash
npm install -g pm2 pm2-windows-startup
```

```bash
pm2-startup install
```

```bash
pm2 start ecosystem.config.js
```

```bash
pm2 save
```

Useful commands:

```bash
pm2 status
```

```bash
pm2 logs wa-assistant
```

```bash
pm2 restart wa-assistant
```

```bash
pm2 stop wa-assistant
```

**Stop your PC from sleeping:** Settings → System → Power → set **Sleep** to **Never** when plugged in. A sleeping PC can't receive messages.

> **No pm2?** Double-click `start.bat` instead. It restarts the assistant if it stops. To launch it at login, press Win+R, type `shell:startup`, and put a shortcut to `start.bat` in that folder.

---

## Telegram commands

| Command | What it does |
|---|---|
| `/status` | Connection status, pending drafts, sends this hour, and Claude spending this month |
| `/pause` | Stop drafting, for example while you're on your phone anyway |
| `/resume` | Start drafting again |
| `/muted` | List muted contacts |
| `/unmute N` | Unmute contact number N from `/muted` |
| `/refresh` | Rebuild all style profiles from scratch |

## Settings (`.env`)

| Setting | Default | Meaning |
|---|---|---|
| `DRAFT_MODEL` | `claude-haiku-5-5` | Writes everyday first drafts. If drafts don't sound like you, set it to `claude-sonnet-5-5`: about 5–10x the cost, but better style matching. |
| `CLAUDE_MODEL` | `claude-sonnet-5-5` | Builds style profiles, writes Regenerate drafts, and takes over if the draft model declines a request. |
| `DEBOUNCE_SECONDS` | `25` | Wait after their last message before drafting |
| `MAX_SENDS_PER_HOUR` | `30` | Safety cap |
| `MIN_SECONDS_BETWEEN_SENDS` | `8` | Safety gap between sends |
| `PROFILE_REBUILD_DAYS` | `60` | How often style profiles are rebuilt with Claude |
| `MY_HISTORY_COUNT` | `200` | How many of your messages to learn from per contact |
| `CONVO_CONTEXT_COUNT` | `20` | Conversation messages given to Claude |
| `CHROME_PATH` | auto | Path to Chrome or Edge, if auto-detect fails |

**Cost:** `/status` shows what you've actually spent this month, calculated from Claude's token counts. Expect very roughly $0.50–1.50 a month at about 10–30 conversations a day. What keeps it low:
- Everyday drafts come from Haiku, which costs about 20 times less than Sonnet. Sonnet handles style profiles and Regenerate.
- Everyday drafts use low "thinking" effort. **Regenerate** thinks harder, since the first try missed.
- Your style profile and example messages are cached by the API for 5 minutes, so follow-up drafts in a back-and-forth conversation cost roughly 30% less.
- Style profiles are rebuilt every 60 days instead of weekly; your example messages still refresh weekly at no cost.
- Stickers and deleted messages don't get an automatic draft. Tap **✍️ Write a draft** if you want one.
- Very long messages are cut to 600 characters before they're sent to Claude.

To spend less: mute contacts you never want drafts for, and use `/pause` while you're on your phone. Set a monthly spending limit in the Claude Console (**Settings → Limits**) as a safety net.

## Troubleshooting

- **No drafts arrive:** run `/status`. Check that WhatsApp shows 🟢 and drafting isn't paused. Then check `pm2 logs wa-assistant`.
- **"WhatsApp disconnected" / LOGOUT:** you removed the linked device from your phone, or WhatsApp logged it out. Delete the `data\wwebjs_auth` folder, run `npm start`, and link again.
- **Stuck on start, or errors about the WhatsApp Web version:** WhatsApp updates its web app often. Run `npm install whatsapp-web.js@latest`, delete `data\wwebjs_cache`, and restart.
- **"Could not find Chrome or Microsoft Edge":** install Chrome from google.com/chrome, or set `CHROME_PATH` in `.env`, for example `CHROME_PATH=C:\Program Files\Google\Chrome\Application\chrome.exe`.
- **Bot doesn't respond to you:** check `TELEGRAM_OWNER_ID` matches the ID the bot gave you, then restart.

## Security notes

`npm audit` reports 5 "high" findings. They all trace to a single package, `extract-zip`, used by Puppeteer to unpack its own Chromium download. No fixed version of it exists yet. That code never runs here, because `.puppeteerrc.cjs` turns the Chromium download off and the assistant uses your installed Chrome or Edge. Don't run `npm audit fix --force`: it downgrades whatsapp-web.js to an older release.

The other findings are fixed:
- Telegram is reached directly with Node's built-in `fetch` (`src/tgclient.js`), with no third-party library.
- `.npmrc` skips whatsapp-web.js's optional cloud-backup packages, which this assistant doesn't use.
- `overrides` in `package.json` pins patched versions of `basic-ftp` and `zod`.

## Files

```
src/index.js      starts everything, connects WhatsApp events to the assistant
src/assistant.js  decides when to draft; handles your button taps (the only send path)
src/whatsapp.js   WhatsApp client, history reading, human-paced sending
src/claude.js     style profiles and drafts (Claude API)
src/telegram.js   Telegram bot, draft cards and buttons
src/tgclient.js   minimal Telegram API client (built-in fetch)
src/store.js      saves profiles, drafts and settings to data/store.json
test/             safety tests: npm test
```
