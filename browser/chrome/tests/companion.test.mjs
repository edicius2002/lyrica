import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

function source(file) {
  return readFileSync(new URL("../" + file, import.meta.url), "utf8");
}

test("the stable extension ID and top-level host grants match the receiver contract", () => {
  const manifest = JSON.parse(source("manifest.json"));
  const hash = createHash("sha256").update(Buffer.from(manifest.key, "base64")).digest("hex");
  const id = Array.from(hash.slice(0, 32), n => String.fromCharCode(97 + parseInt(n, 16))).join("");
  assert.equal(id, "phhhhehmkpmlioankefdhckklhllikim");
  assert.deepEqual(manifest.permissions, ["storage", "tabCapture", "offscreen"]);
  const hosts = ["instagram.com", "www.instagram.com", "youtube.com", "www.youtube.com",
    "music.youtube.com", "open.spotify.com", "soundcloud.com", "www.soundcloud.com"];
  const matches = hosts.map(host => "https://" + host + "/*");
  assert.deepEqual(manifest.host_permissions, ["http://127.0.0.1/*", "https://amp.shazam.com/*", ...matches]);
  assert.equal(manifest.content_scripts.length, 1);
  assert.deepEqual(manifest.content_scripts[0].matches, matches);
  assert.equal(manifest.content_scripts[0].all_frames, false);
});

function pageFixture() {
  let listener;
  let wakes = 0;
  let now = 0;
  const events = new Map();
  class Media { closest() { return null; } }
  const media = Object.assign(new Media(), { volume: 1, readyState: 4, duration: 30, currentTime: 0, playbackRate: 1 });
  const document = {
    title: "Title",
    elements: [media],
    querySelector() { return null; },
    querySelectorAll() { return this.elements; },
    addEventListener(event, callback) { events.set(event, callback); }
  };
  const location = { href: "https://www.instagram.com/reel/one" };
  const runtime = {
    id: "test",
    onMessage: { addListener(callback) { listener = callback; } },
    async sendMessage() { wakes++; return true; }
  };
  const navigator = { mediaSession: {} };
  vm.runInNewContext(source("playback.js"), {
    chrome: { runtime }, performance: { now: () => now }, navigator, document, location, HTMLMediaElement: Media, URL
  });
  return {
    media, document, location, session: navigator.mediaSession,
    get wakes() { return wakes; },
    advance(ms, position) { now += ms; media.currentTime = position; },
    fire(event) { events.get(event)({ target: media }); },
    read() {
      let value;
      listener("measure-playback", { id: "test" }, data => { value = data; });
      return value;
    }
  };
}

test("playback needs one advancing element and resets on SPA navigation, seek, pause and mute", () => {
  const p = pageFixture();
  assert.equal(p.read(), null);
  p.advance(250, 0.25);
  assert.equal(p.read().position, 0.25);
  p.document.elements.push({ ...p.media });
  assert.equal(p.read(), null);
  p.document.elements.pop();
  p.location.href += "/changed";
  assert.equal(p.read(), null);
  p.advance(250, 0.5);
  assert.equal(p.read().title, "Title");
  p.advance(250, 20);
  assert.equal(p.read(), null);
  p.advance(250, 20.25);
  assert.equal(p.read().position, 20.25);
  p.media.paused = true;
  assert.equal(p.read(), null);
  p.media.paused = false;
  p.media.muted = true;
  assert.equal(p.read(), null);
  p.media.muted = false;
  p.document.title = p.location.href;
  assert.equal(p.read(), null);
});

test("a changed YouTube URL cannot attach the next video ID to playback of the old stream", () => {
  const first = "aaaaaaaaaaa", second = "bbbbbbbbbbb";
  const p = pageFixture();
  const watch = id => "https://www.youtube.com/watch?v=" + id;
  p.location.href = watch(first);
  let link = watch(first);
  let ad = false;
  p.media.closest = () => ({ matches: () => ad, querySelector: () => ({ href: link }) });
  const artwork = id => [{ src: "https://i.ytimg.com/vi/" + id + "/hqdefault.jpg" }];
  p.session.metadata = { title: "Same title", artwork: artwork(first) };
  p.read();
  p.advance(250, 0.25); assert.equal(p.read().external_id, "");
  assert.equal(p.read().external_id, "");
  p.advance(250, 0.50); assert.equal(p.read().external_id, first);
  p.location.href = watch(second);
  assert.equal(p.read(), null);
  p.advance(250, 0.75); assert.equal(p.read().external_id, "");
  link = watch(second);
  p.advance(250, 1); assert.equal(p.read().external_id, "");
  p.session.metadata.artwork = artwork(second);
  p.advance(250, 1.25); assert.equal(p.read().external_id, "");
  p.advance(250, 1.50); assert.equal(p.read().external_id, second);
  ad = true;
  p.advance(250, 1.75); assert.equal(p.read().external_id, "");
});

test("a lone YouTube tab gets two quick probes on startup and navigation, even if its ID never confirms", async () => {
  const page = pageFixture();
  const watch = id => "https://www.youtube.com/watch?v=" + id;
  const tab = {id: 1, audible: true, status: "complete", url: watch("aaaaaaaaaaa")};
  page.location.href = tab.url;
  let ad = false;
  page.media.closest = () => ({matches: () => ad, querySelector: () => ({href: tab.url})});
  let now = 0, next, updated;
  const event = {addListener() {}};
  const posted = [];
  const tabs = {
    onUpdated: {addListener(fn) { updated = fn; }}, onRemoved: event, onReplaced: event,
    async query() { return [tab]; },
    async sendMessage() { return page.read(); }
  };
  const ctx = vm.createContext({
    chrome: {tabs, runtime: {onInstalled: event, onStartup: event, onMessage: event},
      storage: {session: {async get() { return {}; }, async set() {}}}},
    crypto, URL, AbortController, performance: {now: () => now},
    setTimeout(fn, ms) { next = {fn, ms}; return next; },
    clearTimeout(timer) { if (timer === next) next = null; },
    async fetch(_, opts) { posted.push(JSON.parse(opts.body)); return {status: 204}; }
  });
  vm.runInContext(source("worker.js"), ctx);
  async function step(ms) {
    assert.equal(next.ms, ms);
    now += ms;
    page.advance(ms, now / 1000);
    await next.fn();
  }
  await ctx.refresh();
  assert.equal(posted.at(-1).uncertain, true);
  await step(250);
  assert.equal(posted.at(-1).tabs[0].external_id, "");
  await step(250);
  assert.equal(posted.at(-1).tabs[0].external_id, "aaaaaaaaaaa");
  assert.equal(next.ms, 1400);
  for (const id of ["bbbbbbbbbbb", "ccccccccccc"]) {
    ad = id === "ccccccccccc";
    page.location.href = tab.url = watch(id);
    updated(tab.id, {url: tab.url});
    await step(250);
    assert.equal(posted.at(-1).uncertain, true);
    await step(250);
    assert.equal(posted.at(-1).tabs[0].external_id, "");
    await step(250);
    assert.equal(posted.at(-1).tabs[0].external_id, ad ? "" : id);
    assert.equal(next.ms, 1400);
  }
  await step(1400);
  assert.equal(next.ms, 1400);
});

test("Spotify confirms the current track widget even on a playlist, never the browsed path alone", () => {
  const p = pageFixture();
  const id = "a".repeat(22);
  const link = { href: "https://open.spotify.com/track/" + id, textContent: "Old song" };
  p.session.metadata = { title: "Song" };
  p.location.href = "https://open.spotify.com/playlist/" + "b".repeat(22);
  p.document.querySelector = selector => selector.includes("now-playing-widget") ? link : null;
  p.read();
  p.advance(250, 0.25); assert.equal(p.read().external_id, "");
  link.textContent = "Song";
  p.advance(250, 0.50); assert.equal(p.read().external_id, "");
  p.advance(250, 0.75); assert.equal(p.read().external_id, id);
  p.document.querySelector = () => null;
  p.location.href = link.href;
  assert.equal(p.read(), null);
  p.advance(250, 1); assert.equal(p.read().external_id, "");
  p.advance(250, 1.25); assert.equal(p.read().external_id, "");
});

test("SoundCloud only accepts a track ID bound directly to the measured stream", () => {
  const p = pageFixture();
  p.location.href = "https://soundcloud.com/artist/browsed-track";
  p.media.currentSrc = "https://api.soundcloud.com/tracks/1234/stream?secret=redacted";
  p.read(); p.advance(250, 0.25); p.read();
  p.advance(250, 0.5); assert.equal(p.read().external_id, "1234");
  p.media.currentSrc = "https://example.test/tracks/1234/stream";
  assert.equal(p.read(), null);
  p.advance(250, 0.75); assert.equal(p.read().external_id, "");
});

test("SoundCloud's numeric app link must describe the same track as the active player", () => {
  const p = pageFixture();
  p.location.href = "https://soundcloud.com/forss/flickermood";
  const link = { href: p.location.href, querySelector: () => ({ textContent: "Flickermood" }) };
  p.session.metadata = { title: "Flickermood" };
  p.document.querySelector = selector => ({
    "a.playbackSoundBadge__titleLink": link, 'link[rel="canonical"]': p.location,
    'meta[property="al:ios:url"]': { content: "soundcloud://sounds:293" }
  })[selector];
  p.read(); p.advance(250, 0.25); p.read();
  p.advance(250, 0.5); assert.equal(p.read().external_id, "293");
  p.location.href = "https://soundcloud.com/forss/another-track";
  assert.equal(p.read(), null);
  p.advance(250, 0.75); p.read();
  p.advance(250, 1); assert.equal(p.read().external_id, "");
});

test("an Instagram reel ID must also belong to the article containing the video", () => {
  const p = pageFixture();
  p.location.href = "https://www.instagram.com/reel/Dd1gQBsCWE8/";
  const link = { href: p.location.href };
  p.media.closest = () => ({ querySelector: () => ({ closest: () => link }) });
  p.read(); p.advance(250, 0.25); p.read();
  p.advance(250, 0.5); assert.equal(p.read().external_id, "Dd1gQBsCWE8");
  link.href = "https://www.instagram.com/reel/somethingelse/";
  p.advance(250, 0.75); assert.equal(p.read().external_id, "");
});

test("speed changes invalidate the reading until the clock advances again at normal speed", () => {
  const p = pageFixture();
  p.read();
  p.advance(250, 0.25);
  assert.equal(p.read().position, 0.25);
  p.media.playbackRate = 2;
  p.fire("ratechange");
  assert.equal(p.wakes, 1);
  assert.equal(p.read(), null);
  p.advance(250, 0.75);
  assert.equal(p.read(), null);
  p.media.playbackRate = 1;
  p.fire("ratechange");
  assert.equal(p.wakes, 2);
  assert.equal(p.read(), null);
  p.advance(250, 1);
  assert.equal(p.read().position, 1);
});

test("a timeupdate wakes a sleeping worker after a long gap and requires fresh clock progress", () => {
  const p = pageFixture();
  p.read();
  p.advance(300, 0.3);
  assert.equal(p.read().title, "Title");
  p.advance(18_000, 18.3);
  p.fire("timeupdate");
  assert.equal(p.wakes, 1);
  assert.equal(p.read(), null);
  p.advance(250, 18.55);
  assert.equal(p.read().position, 18.55);
  p.advance(1900, 18.55);
  assert.equal(p.read(), null);
});

test("browser-specific reports never fall back to a Chrome identity", async () => {
  const brave = { brave: { async isBrave() { return true; } }, userAgent: "Chrome/120" };
  for (const [navigator, override, browser] of [
    [brave, undefined, "brave"],
    [{userAgentData: {brands: [{brand: "Brave"}]}}, undefined, "brave"],
    [{userAgent: "Chrome/120 Edg/120"}, undefined, "edge"],
    [{userAgent: "Chrome/120 OPR/105"}, undefined, "opera"],
    [{userAgent: "Chrome/120"}, "vivaldi", "vivaldi"],
    [{userAgent: "Chrome/120"}, "arc", "arc"],
    [{userAgent: "Chrome/120"}, "chromium", "chromium"]
  ]) {
    const event = {addListener() {}};
    const sent = [];
    const ctx = vm.createContext({
      navigator, crypto, performance, AbortController, setTimeout, clearTimeout,
      chrome: {
        tabs: {onUpdated: event, onRemoved: event, onReplaced: event},
        runtime: {onInstalled: event, onStartup: event, onMessage: event},
        storage: {
          local: {async get() { return {browser: override}; }},
          session: {async get() {return {};}, async set() {}}
        }
      },
      async fetch(_, opts) { sent.push(JSON.parse(opts.body)); return {status: 400}; }
    });
    vm.runInContext(source("worker.js"), ctx);
    await ctx.publish([{site: "YouTube", external_id: "aaaaaaaaaaa", dj_set: true}], false);
    assert.equal(sent.length, 1);
    assert.equal(sent[0].version, 3);
    assert.equal(sent[0].browser, browser);
    assert.equal(sent[0].tabs[0].dj_set, true);
  }
});

test("audible competitors, including muted tabs retained by Windows, prevent attribution", async () => {
  const known = { id: 1, audible: true, status: "complete", url: "https://music.youtube.com/watch?v=private" };
  const unknown = { id: 2, audible: true };
  let audible = [known, unknown];
  let reading = {};
  let sender;
  const posted = [];
  let status = 204;
  const event = { addListener() {} };
  const tabs = {
    onUpdated: event, onRemoved: event, onReplaced: event,
    async query(filter) { assert.equal(filter.audible, true); return audible; },
    async sendMessage(id, message, options) {
      assert.equal(id, known.id);
      assert.equal(options.frameId, 0);
      assert.equal(message, "measure-playback");
      return { title: "Title", artist: "Artist", position: 3, duration: 90, ...reading };
    }
  };
  function worker() {
    const ctx = vm.createContext({
      chrome: { tabs, runtime: { onInstalled: event, onStartup: event, onMessage: event }, storage: { session: {
        async get() { return { sender: structuredClone(sender) }; },
        async set(state) { sender = structuredClone(state.sender); }
      } } },
      crypto, performance, URL, AbortController,
      setTimeout() {}, clearTimeout() {},
      async fetch(url, opts) {
        assert.equal(url, "http://127.0.0.1:43829/v1/tabs");
        posted.push(JSON.parse(opts.body));
        return { status };
      }
    });
    vm.runInContext(source("worker.js"), ctx);
    return ctx.refresh;
  }
  const refresh = worker();
  await refresh();
  assert.equal(posted[0].uncertain, true);
  assert.equal(posted[0].version, 2);
  assert.deepEqual(posted[0].tabs, [{ site: "YouTube Music", title: "Title", artist: "Artist", duration: 90, position: 3, external_id: "" }]);
  unknown.mutedInfo = { muted: true };
  await refresh();
  assert.equal(posted[1].uncertain, true);
  assert.deepEqual(posted[1].tabs, posted[0].tabs);
  audible = [known, { ...known, id: 3, mutedInfo: { muted: true } }];
  await refresh();
  assert.equal(posted[2].uncertain, true);
  assert.deepEqual(posted[2].tabs, posted[0].tabs);
  audible = [known];
  await refresh();
  assert.equal(posted[3].uncertain, false);
  const resumed = worker();
  known.mutedInfo = { muted: true };
  await resumed();
  assert.deepEqual(posted[4], { version: 2, client: posted[0].client, sequence: 5, tabs: [], uncertain: true });
  await resumed();
  assert.deepEqual(posted[5], { version: 2, client: posted[0].client, sequence: 6, tabs: [], uncertain: true });
  audible = [];
  await resumed();
  assert.deepEqual(posted[6], { version: 2, client: posted[0].client, sequence: 7, tabs: [], uncertain: false });
  await resumed();
  assert.equal(posted.length, 7);
  status = 400;
  audible = [known];
  known.mutedInfo = { muted: false };
  await resumed();
  assert.equal(posted[7].version, 2);
  assert.deepEqual(posted[8], { client: posted[0].client, sequence: 8, uncertain: false,
    tabs: [{ site: "YouTube Music", title: "Title", artist: "Artist", duration: 90, position: 3 }] });
  status = 204;
  const updated = worker();
  reading = { page: known.url, external_id: "aaaaaaaaaaa" };
  await updated();
  assert.equal(posted.at(-1).tabs[0].external_id, "aaaaaaaaaaa");
  assert.equal(JSON.stringify(posted.at(-1)).includes(known.url), false);
  reading.page = "https://music.youtube.com/watch?v=bbbbbbbbbbb";
  await updated();
  assert.deepEqual(posted.at(-1).tabs, []);
  assert.equal(posted.at(-1).uncertain, true);
  known.url = "https://www.youtube.com/watch?v=aaaaaaaaaaa";
  reading = { page: known.url, external_id: "aaaaaaaaaaa", dj_set: true };
  await updated();
  assert.equal(posted.at(-1).tabs[0].dj_set, true);
  audible.push(unknown);
  await updated();
  assert.equal(posted.at(-1).tabs[0].dj_set, undefined);
});

test("only confirmed YouTube videos relay public chapter titles, never links or captions", () => {
  const p = pageFixture();
  p.location.href = "https://www.youtube.com/watch?v=aaaaaaaaaaa";
  p.media.duration = 800;
  p.media.closest = () => ({ matches: () => false, querySelector: () => ({ href: p.location.href }) });
  p.session.metadata = { title: "New DJ mix", chapterInfo: [
    { startTime: 0, title: "A - B" }, { startTime: 60, title: "C - D" },
    { startTime: 120, title: "E - F" }, { startTime: 180, title: "https://example.org/" }
  ] };
  p.read();
  p.advance(250, .25); assert.equal(p.read().chapters, undefined);
  p.advance(250, .5);
  assert.equal(p.read().chapters, "0:00 A - B\n1:00 C - D\n2:00 E - F\n3:00 ID - ID");
  p.session.metadata.chapterInfo = [];
  p.media.textTracks = [{ kind: "captions", cues: [{ startTime: 0, text: "hello" }] }];
  assert.equal(p.read().chapters, undefined);
});

test("unseen sets relay only timed credits from the current YouTube description", () => {
  const p = pageFixture();
  p.location.href = "https://www.youtube.com/watch?v=65dLci0zbIw";
  p.media.duration = 5600;
  const desc = {textContent: [
    "Private note without timestamp", "Tracklist", "[0:00:00] Artist A - North",
    "4:12 Duo B – Amore", "9:02 Artist C - Endlessly (Remix)",
    "10:00 Another - https://example.com", "11:10 Unknown",
    "12:00 Contact - hello@example.com"].join("\n")};
  const watch = { getAttribute: () => "65dLci0zbIw", querySelector: () => desc };
  const player = { matches: () => false, closest: () => watch, querySelector: () => null };
  p.media.closest = s => s.startsWith("ytd-watch") ? watch : player;
  p.session.metadata = {title: "Seattle at Gas Works Park"};
  p.read(); p.advance(250, .25); p.read(); p.advance(250, .5);
  const sample = p.read();
  assert.equal(sample.external_id, "65dLci0zbIw");
  assert.equal(sample.chapters, "0:00:00 Artist A - North\n4:12 Duo B – Amore\n9:02 Artist C - Endlessly (Remix)\n10:00 ID - ID\n11:10 ID - ID\n12:00 ID - ID");
  desc.textContent = "A note #DJSetup";
  assert.equal(p.read().dj_set, undefined);
  for (const tag of ["#set", "#DJSet", "#DJMix", "#LiveSet", "#FullSet"]) {
    desc.textContent = "A note " + tag;
    assert.equal(p.read().dj_set, true);
  }
  assert.equal(JSON.stringify(p.read()).includes("A note"), false);
  desc.textContent += "\n0:00 A - One\n2:00 B - Two\n4:00 C - Three";
  watch.getAttribute = () => "bbbbbbbbbbb";
  assert.equal(p.read().chapters, undefined);
  assert.equal(p.read().dj_set, undefined);
});
