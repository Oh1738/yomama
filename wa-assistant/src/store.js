// Tiny JSON file store. Everything lives in data/store.json.
// Writes go to a temp file first and are then renamed, so a crash or power
// cut mid-write can't corrupt the store.
const fs = require('fs');
const path = require('path');

const EMPTY = () => ({
  profiles: {}, // chatId -> { profile, builtAt, sampleCount, name }
  globalProfile: null, // { profile, builtAt, sampleCount } — used for new / unsaved contacts
  muted: {}, // chatId -> display name
  drafts: {}, // draftId -> draft record (see index.js)
  sendLog: [], // timestamps (ms) of sends, for rate limiting
  paused: false,
});

class Store {
  constructor(dir) {
    this.dir = dir;
    this.file = path.join(dir, 'store.json');
    fs.mkdirSync(dir, { recursive: true });
    this.data = EMPTY();
    if (fs.existsSync(this.file)) {
      try {
        this.data = { ...EMPTY(), ...JSON.parse(fs.readFileSync(this.file, 'utf8')) };
      } catch (err) {
        const backup = `${this.file}.broken-${Date.now()}`;
        fs.copyFileSync(this.file, backup);
        console.error(`[store] store.json was unreadable; saved a copy to ${backup} and started fresh.`);
      }
    }
    this.pruneDrafts();
  }

  save() {
    const tmp = `${this.file}.tmp`;
    fs.writeFileSync(tmp, JSON.stringify(this.data, null, 2), 'utf8');
    fs.renameSync(tmp, this.file);
  }

  // Keep the file small: forget finished drafts after 7 days.
  pruneDrafts() {
    const cutoff = Date.now() - 7 * 24 * 3600 * 1000;
    for (const [id, d] of Object.entries(this.data.drafts)) {
      if (d.status !== 'pending' && d.createdAt < cutoff) delete this.data.drafts[id];
    }
    const hourAgo = Date.now() - 3600 * 1000;
    this.data.sendLog = this.data.sendLog.filter((t) => t > hourAgo);
  }
}

module.exports = { Store };
