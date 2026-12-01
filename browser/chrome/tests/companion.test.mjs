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
  assert.deepEqual(manifest.permissions, ["storage"]);
  const hosts = ["instagram.com", "www.instagram.com", "youtube.com", "www.youtube.com",
    "music.youtube.com", "open.spotify.com", "soundcloud.com", "www.soundcloud.com"];
  const matches = hosts.map(host => "https://" + host + "/*");
  assert.deepEqual(manifest.host_permissions, ["http://127.0.0.1/*", ...matches]);
  assert.equal(manifest.content_scripts.length, 1);
  assert.deepEqual(manifest.content_scripts[0].matches, matches);
  assert.equal(manifest.content_scripts[0].all_frames, false);
});

function pageFixture() {
  let listener;
  let wakes = 0;
  let now = 0;
  const events = new Map();
  class Media {}
  const media = Object.assign(new Media(), { volume: 1, readyState: 4, duration: 30, currentTime: 0, playbackRate: 1 });
  const document = {
    title: "Title",
    elements: [media],
    querySelectorAll() { return this.elements; },
    addEventListener(event, callback) { events.set(event, callback); }
  };
  const location = { href: "https://www.instagram.com/reel/one" };
  const runtime = {
    id: "test",
    onMessage: { addListener(callback) { listener = callback; } },
    async sendMessage() { wakes++; return true; }
  };
  vm.runInNewContext(source("playback.js"), {
    chrome: { runtime }, performance: { now: () => now }, navigator: {}, document, location, HTMLMediaElement: Media
  });
  return {
    media, document, location,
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

test("audible competitors, including muted tabs retained by Windows, prevent attribution", async () => {
  const known = { id: 1, audible: true, status: "complete", url: "https://music.youtube.com/watch?v=private" };
  const unknown = { id: 2, audible: true };
  let audible = [known, unknown];
  let sender;
  const posted = [];
  const event = { addListener() {} };
  const tabs = {
    onUpdated: event, onRemoved: event, onReplaced: event,
    async query(filter) { assert.equal(filter.audible, true); return audible; },
    async sendMessage(id, message, options) {
      assert.equal(id, known.id);
      assert.equal(options.frameId, 0);
      assert.equal(message, "measure-playback");
      return { title: "Title", artist: "Artist", position: 3, duration: 90 };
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
      }
    });
    vm.runInContext(source("worker.js"), ctx);
    return ctx.refresh;
  }
  const refresh = worker();
  await refresh();
  assert.equal(posted[0].uncertain, true);
  assert.deepEqual(posted[0].tabs, [{ site: "YouTube Music", title: "Title", artist: "Artist", duration: 90, position: 3 }]);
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
  assert.deepEqual(posted[4], { client: posted[0].client, sequence: 5, tabs: [], uncertain: true });
  await resumed();
  assert.deepEqual(posted[5], { client: posted[0].client, sequence: 6, tabs: [], uncertain: true });
  audible = [];
  await resumed();
  assert.deepEqual(posted[6], { client: posted[0].client, sequence: 7, tabs: [], uncertain: false });
  await resumed();
  assert.equal(posted.length, 7);
});
