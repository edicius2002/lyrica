import init from "./vendor/shazamio-core/shazamio-core.mjs";
import { signature, identify, scan } from "./fingerprint.mjs";

const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

async function listen({token, streamId}, respond) {
  let stream, context;
  const check = fields => chrome.runtime.sendMessage({to: "worker", token, ...fields});
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: {mandatory: {chromeMediaSource: "tab", chromeMediaSourceId: streamId}}, video: false
    });
    context = new AudioContext();
    const source = context.createMediaStreamSource(stream);
    source.connect(context.destination);
    await context.resume();
    await Promise.all([init(), context.audioWorklet.addModule("sample.js")]);
    const node = new AudioWorkletNode(context, "sample", {
      channelCount: 1, channelCountMode: "explicit", numberOfOutputs: 0
    });
    source.connect(node);
    respond(true);
    async function read() {
      const at = await check();
      if (at === "stop") return "stop";
      if (!Number.isFinite(at)) return null;
      const samples = await new Promise(resolve => {
        const timeout = setTimeout(() => resolve(null), 13000);
        node.port.onmessage = ({data}) => { clearTimeout(timeout); resolve(data); };
        node.port.postMessage("read");
      });
      const end = await check();
      if (end === "stop") return "stop";
      if (!samples || !Number.isFinite(end) || Math.abs(end - at - 10) > 0.65) return null;
      return {sig: signature(samples, context.sampleRate), at, end, finished: performance.now()};
    }
    await scan({
      read, lookup: identify, delay, running: () => stream.active,
      async publish(result, {end, finished}) {
        const expected = end + (performance.now() - finished) / 1000;
        const position = await check({result, expected});
        if (position === "stop") return "stop";
        return Number.isFinite(position) && Math.abs(position - expected) <= 1;
      }
    });
  } catch {
    respond(false);
  } finally {
    stream?.getTracks().forEach(track => track.stop());
    await context?.close();
    await check({ended: true}).catch(() => {});
  }
}

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (sender.id !== chrome.runtime.id || message?.to !== "listener") return;
  listen(message, respond);
  return true;
});
