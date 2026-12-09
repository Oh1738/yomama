// Don't download a separate Chromium: the assistant uses the Chrome or
// Edge already installed on your PC (Edge comes with Windows 10/11).
// This also means puppeteer never runs its zip-extraction code.
module.exports = { skipDownload: true };
