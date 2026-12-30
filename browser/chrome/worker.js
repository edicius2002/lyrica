if (typeof importScripts === "function") importScripts("recognition.js");
const endpoint = "http://127.0.0.1:43829/v1/tabs";
const sites = new Map([
  ["instagram.com", "Instagram"],
  ["www.instagram.com", "Instagram"],
  ["youtube.com", "YouTube"],
  ["www.youtube.com", "YouTube"],
  ["music.youtube.com", "YouTube Music"],
  ["open.spotify.com", "Spotify Web"],
  ["soundcloud.com", "SoundCloud"],
  ["www.soundcloud.com", "SoundCloud"]
]);

function siteOf(address) {
  if (!address) return;
  const url = new URL(address);
  if (url.protocol === "https:" && !url.port) return sites.get(url.hostname);
}

async function readTab(tab) {
  const site = siteOf(tab.url);
  if (!site || tab.status !== "complete" || tab.pendingUrl) return null;
  let timer;
  try {
    // A discarded or unresponsive renderer must not delay other tabs.
    const reading = await Promise.race([
      chrome.tabs.sendMessage(tab.id, "measure-playback", { frameId: 0 }),
      new Promise(resolve => { timer = setTimeout(() => resolve(null), 350); })
    ]);
    if (reading?.title) {
      if (reading.page !== undefined && reading.page !== tab.url) return null;
      const { title, artist, duration, position } = reading;
      const external_id = reading.page === tab.url ? reading.external_id || "" : "";
      const tabData = { site, title, artist, duration, position, external_id };
      if (site === "YouTube" && external_id) {
        if (reading.chapters) tabData.chapters = reading.chapters;
        if (reading.dj_set === true) tabData.dj_set = true;
      }
      return tabData;
    }
  } catch {
    // Includes tabs opened before installation, or closed during measurement.
  } finally {
    clearTimeout(timer);
  }
  return null;
}

let session;
let legacyUntil = 0;
async function browserFamily() {
  // A browser can deliberately use Chrome's UA. Allow an explicit, local
  // choice per profile and never send user agents or brand lists to Lyrica.
  const {browser} = await chrome.storage.local?.get("browser") || {};
  if (["brave", "edge", "opera", "vivaldi", "arc", "chromium", "chrome"].includes(browser)) {
    return browser;
  }
  const nav = globalThis.navigator;
  const brands = nav?.userAgentData?.brands?.map(item => item.brand) || [];
  const ua = nav?.userAgent || "";
  if (brands.includes("Brave") || await nav?.brave?.isBrave?.()) return "brave";
  if (brands.includes("Microsoft Edge") || /\bEdg\//.test(ua)) return "edge";
  if (brands.includes("Opera") || /\bOPR\//.test(ua)) return "opera";
  if (brands.includes("Vivaldi") || /\bVivaldi\//.test(ua)) return "vivaldi";
  if (brands.includes("Arc")) return "arc";
  return "chrome";
}

async function publish(tabs, uncertain) {
  if (!session) {
    const saved = await chrome.storage.session.get("sender");
    session = saved.sender || { client: crypto.randomUUID(), sequence: 0, active: false };
  }
  const active = tabs.length > 0 || uncertain;
  if (!active && !session.active) return;
  session.active = active;
  session.sequence++;
  // Reserve the sequence before sending, including across worker restarts.
  await chrome.storage.session.set({ sender: session });
  const { client, sequence } = session;
  const browser = await browserFamily();
  const controller = new AbortController();
  const cutoff = setTimeout(() => controller.abort(), 700);
  const send = body => fetch(endpoint, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    credentials: "omit",
    redirect: "error",
    cache: "no-store",
    referrerPolicy: "no-referrer",
    signal: controller.signal
  });
  try {
    if (browser !== "chrome" || performance.now() >= legacyUntil) {
      // Only one unambiguous tab may contribute a bounded chapter list.
      const basic = tabs.map(({ chapters, recognition, dj_set, ...rest }) => rest);
      const extra = !uncertain && tabs.length === 1 &&
        (tabs[0].chapters || tabs[0].recognition || tabs[0].dj_set);
      const report = {client, sequence, tabs: extra ? tabs : basic, uncertain};
      if (browser !== "chrome") {
        // Older desktops would attribute a v1/v2 report to Chrome.
        await send({version: 3, browser, ...report});
        return;
      }
      let response = await send({version: 2, ...report});
      // Preserve chapters and recognition on desktops predating set tags.
      if (response.status === 400 && extra && tabs[0].dj_set) {
        const { dj_set, ...tab } = tabs[0];
        tabs = [tab];
        response = await send({ version: 2, client, sequence, tabs, uncertain });
      }
      // An older desktop knows the four-field confirmed reading only.
      const reading = extra && tabs[0].recognition;
      if (response.status === 400 && (reading?.candidate || reading?.first)) {
        const {artist, title, at, offset} = reading;
        const recognition = reading.candidate ? "listening" : {artist, title, at, offset};
        response = await send({version: 2, client, sequence,
          tabs: [{...tabs[0], recognition}], uncertain});
      }
      if (extra && response.status === 400) {
        response = await send({ version: 2, client, sequence, tabs: basic, uncertain });
      }
      if (response.status !== 400) return;
      // Installed v1 overlays reject the new schema. Probe again after an upgrade.
      legacyUntil = performance.now() + 60_000;
    }
    const legacyTabs = tabs.map(({ site, title, artist, duration, position }) =>
      ({ site, title, artist, duration, position }));
    await send({ client, sequence, tabs: legacyTabs, uncertain });
  } catch {
    // Lyrica may be closed. The next active snapshot is self-contained.
  } finally {
    clearTimeout(cutoff);
  }
}

let timer;
let running = false;
let pending = false;
let revision = 0;
let lastStart = -Infinity;
let probeTab;
let probesLeft = 0;

// A fresh stream needs a baseline, an advancing clock and a second matching
// video ID. Use the existing 250 ms throttle for just those two follow-ups.
function needsVideoProbe(tab, reading) {
  if (!tab || tab.status !== "complete" || tab.pendingUrl || reading?.external_id ||
      !["YouTube", "YouTube Music"].includes(siteOf(tab.url))) {
    probeTab = undefined;
    return false;
  }
  if (probeTab !== tab.id) {
    probeTab = tab.id;
    probesLeft = 2;
  }
  if (!probesLeft) return false;
  probesLeft--;
  return true;
}

function schedule(delay = 0) {
  clearTimeout(timer);
  if (running) {
    pending = true;
    return;
  }
  timer = setTimeout(refresh, Math.max(delay, 250 - (performance.now() - lastStart)));
}

async function refresh() {
  running = true;
  pending = false;
  lastStart = performance.now();
  const started = revision;
  let audible = false;
  try {
    const all = await chrome.tabs.query({ audible: true });
    // Tab capture reroutes sound through the extension's offscreen document.
    if (typeof captureTab === "function") await captureTab(all);
    const playing = all.filter(tab => !tab.mutedInfo?.muted);
    audible = all.length > 0;
    const readings = playing.length <= 16 ? await Promise.all(playing.map(readTab)) : [];
    if (started !== revision) return;
    const tabs = readings.filter(Boolean);
    if (needsVideoProbe(all.length === 1 ? playing[0] : undefined, tabs[0])) pending = true;
    if (all.length === 1 && tabs.length === 1 && typeof attachRecognition === "function") {
      attachRecognition(all[0], tabs[0]);
    }
    // Windows can retain a playing tab as its media session after Chrome mutes it.
    await publish(tabs, tabs.length !== all.length);
  } finally {
    running = false;
    if (pending) schedule();
    else if (audible) schedule(1400 - (performance.now() - lastStart));
  }
}

function invalidate() {
  revision++;
  schedule();
}

chrome.tabs.onUpdated.addListener((id, change) => {
  if (id === probeTab && "url" in change) probeTab = undefined;
  if ("audible" in change || "mutedInfo" in change || "url" in change || "status" in change) invalidate();
});
chrome.tabs.onRemoved.addListener(invalidate);
chrome.tabs.onReplaced.addListener(invalidate);
chrome.runtime.onStartup.addListener(invalidate);
chrome.runtime.onInstalled.addListener(invalidate);
chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (message === "playback-changed" && sender.id === chrome.runtime.id &&
      sender.frameId === 0 && siteOf(sender.url)) {
    schedule();
    respond(Boolean(sender.tab?.audible));
  }
});
