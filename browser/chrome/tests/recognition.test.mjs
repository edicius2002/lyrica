import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import vm from "node:vm";
import {initSync} from "../vendor/shazamio-core/shazamio-core.mjs";
import {signature, identify, consistent} from "../fingerprint.mjs";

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
