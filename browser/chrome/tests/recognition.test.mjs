import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import vm from "node:vm";
import {initSync} from "../vendor/shazamio-core/shazamio-core.mjs";
import {signature, identify, consistent, scan} from "../fingerprint.mjs";

const read = path => readFileSync(new URL("../" + path, import.meta.url));
initSync(read("vendor/shazamio-core/shazamio-core_bg.wasm"));

test("local PCM becomes only a signature, never a video locator or audio upload", async t => {
  assert.equal(signature(new Float32Array(480000), 48000), null);
  const pcm = Float32Array.from({length: 480000}, (_, i) => Math.sin(i * (0.02 + i * 1e-7)));
  const sig = signature(pcm, 48000);
  assert.match(sig.uri, /^data:audio\/vnd.shazam.sig;base64,/);
  assert.ok(Math.abs(sig.samplems - 10000) < 20);
  t.mock.method(globalThis, "fetch", async (url, opts) => {
    assert.equal(new URL(url).origin, "https://amp.shazam.com");
    assert.equal(opts.credentials, "omit");
    const body = JSON.parse(opts.body);
    assert.deepEqual(body.signature, sig);
    assert.deepEqual(Object.keys(body).sort(), ["context","geolocation","signature","timestamp","timezone"]);
    return Response.json({track:{title:"Track", subtitle:"DJ"}, matches:[{offset:50}]});
  });
  const hit = await identify({...sig, pcm, external_id:"private"}, 803);
  assert.deepEqual(hit, {artist:"DJ",title:"Track",at:803,offset:50});
  assert.ok(consistent(hit, {...hit, at:815, offset:62.3}));
  for (const next of ["miss", "error", hit, {...hit, at:815, offset:73},
                       {...hit, at:815, offset:62, title:"Other"}]) assert.ok(!consistent(hit, next));
});

test("capture starts only on click, binds to one video, and stops on navigation", async () => {
  const events = {};
  const event = name => ({addListener(fn) { events[name] = fn; }});
  const tab = {id:5, active:true, url:"https://www.youtube.com/watch?v=mzbqVEe-Hk8"};
  const data = {duration:7326, position:452, external_id:"mzbqVEe-Hk8"};
  let starts = 0, stops = 0, token;
  const chrome = {
    action:{onClicked:event("click"), async setTitle(){}, async setBadgeText(){}},
    tabs:{onUpdated:event("update"), onRemoved:event("remove"), onReplaced:event("replace"),
          async get(){return tab;}},
    offscreen:{async createDocument(){}, async closeDocument(){stops++;}},
    runtime:{onMessage:event("message"),getURL:p=>p, async getContexts(){return [];},
             async sendMessage(m){token=m.token; return true;}},
    tabCapture:{async getMediaStreamId(opts){assert.equal(opts.targetTabId,5); starts++; return "id";}}
  };
  const ctx = vm.createContext({chrome, crypto, URL, invalidate(){}, readTab:async()=>data,
    siteOf:url => new URL(url).hostname === "www.youtube.com" ? "YouTube" : ""});
  vm.runInContext(read("recognition.js").toString(),ctx);
  await events.click({...tab, url:"https://other.test/watch?v=mzbqVEe-Hk8"});
  assert.equal(starts,0);
  await events.click(tab);
  assert.equal(starts,1);
  assert.equal(await ctx.checkpoint({token:"stale"}),"stop");
  const result = {artist:"DJ",title:"Track",at:440,offset:50};
  const candidate = {...result, candidate:true};
  await ctx.checkpoint({token,result:candidate,expected:452});
  const provisional = {external_id:data.external_id, position:452};
  ctx.attachRecognition(tab,provisional);
  assert.equal(provisional.recognition.candidate,true);
  assert.equal(await ctx.checkpoint({token,result,expected:469}),null);
  ctx.attachRecognition(tab,provisional);
  assert.equal(provisional.recognition,"listening");
  await ctx.checkpoint({token,result});
  ctx.attachRecognition({...tab,id:8},data);
  assert.equal(data.recognition,undefined);
  ctx.attachRecognition(tab,data);
  assert.equal(data.recognition,result);
  data.position = 1300;
  ctx.attachRecognition(tab,data);
  assert.equal(data.recognition,"listening");
  tab.url = "https://www.youtube.com/watch?v=JPZ9au04nnc";
  events.update(5,{url:tab.url},tab);
  assert.equal(stops,1);
  assert.equal(await ctx.checkpoint({token}),"stop");
});

test("scan prepares a second sample before the first response and needs two clocks", async () => {
  const sent = [], fetched = [];
  let reads = 0;
  await scan({
    running: () => true, delay: async () => {},
    read: async () => reads++ < 2 ? {sig:{}, at:100 + (reads - 1) * 10} : "stop",
    lookup: async (_, at) => {
      await Promise.resolve();
      fetched.push([at, reads]);
      return {artist:"A", title:"Track", at, offset:at - 80};
    },
    publish: async result => { sent.push(result); return true; }
  });
  assert.deepEqual(fetched, [[100,2],[110,2]]);
  assert.equal(sent[0].candidate, true);
  assert.deepEqual(sent[1], {artist:"A",title:"Track",at:110,offset:30,first:[100,20]});
});

test("a rejected sample or changed title never forms a confirmed pair", async () => {
  for (const seek of [false, true]) {
    let cursor = 0;
    const sent = [];
    await scan({
      running: () => true, delay: async () => {},
      read: async () => cursor < 3 ? {sig:{}, at:cursor++ * 10} : "stop",
      lookup: async (_, at) => ({artist:"A", title: seek ? "One" : String(at), at, offset:at}),
      publish: async hit => { sent.push(hit); return !seek || hit.at !== 0; }
    });
    assert.ok(sent.every(item => item.candidate));
  }
});

test("only an accepted miss can reuse the next window and it still needs a new pair", async () => {
  for (const accepted of [true, false]) {
    let cursor = 0;
    const requests = [], sent = [], waits = [];
    await scan({
      running: () => true,
      read: async () => ({sig:{}, at:cursor++ * 10}),
      lookup: async (_, at) => {
        requests.push(at);
        return at === 0 ? "miss" : {artist:"A", title:"Track", at, offset:at};
      },
      publish: async result => {
        sent.push(result);
        if (sent.length === 3) return "stop";
        return result === "miss" ? accepted : true;
      },
      delay: async ms => waits.push(ms)
    });
    const first = accepted ? 10 : 20;
    assert.deepEqual(requests, [0, first, first + 10]);
    assert.deepEqual(waits, [1200]);
    assert.equal(sent[1].candidate, true);
    assert.deepEqual(sent[2].first, [first, first]);
  }
});

test("the 50 s error cooldown overlaps a discarded read and blocks fresh sampling", async () => {
  let finishRead, finishCooldown;
  const events = [];
  let reads = 0;
  const scanning = scan({
    running: () => true,
    read: async () => {
      events.push(++reads);
      if (reads === 1) return {sig:{}, at:0};
      if (reads === 2) return new Promise(resolve => { finishRead = resolve; });
      return "stop";
    },
    lookup: async () => { throw Error("offline"); },
    publish: async result => { events.push(result); return true; },
    delay: ms => new Promise(resolve => { events.push(ms); finishCooldown = resolve; })
  });
  await new Promise(setImmediate);
  assert.deepEqual(events, [1, 2, 50000, "error"]);
  finishRead({sig:{}, at:10});
  await new Promise(setImmediate);
  assert.equal(reads, 2);
  finishCooldown();
  await scanning;
  assert.deepEqual(events, [1, 2, 50000, "error", 3]);
});
