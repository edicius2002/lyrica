import init from "./vendor/shazamio-core/shazamio-core.mjs";
import { signature, identify, consistent } from "./fingerprint.mjs";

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
    let previous;
    while (stream.active) {
      const at = await check();
      if (at === "stop") break;
      if (!Number.isFinite(at)) {
        await delay(1500);
        continue;
      }
      let samples = await new Promise(resolve => {
        const timeout = setTimeout(() => resolve(null), 13000);
        node.port.onmessage = ({data}) => { clearTimeout(timeout); resolve(data); };
        node.port.postMessage("read");
      });
      const end = await check();
      if (end === "stop") break;
      if (!samples || !Number.isFinite(end) || Math.abs(end - at - 10) > 0.65) continue;
      const sig = signature(samples, context.sampleRate);
      samples = null;
      let result = "miss";
      if (sig) {
        try { result = await identify(sig, at); }
        catch { result = "error"; }
      }
      const confirmed = consistent(previous, result);
      previous = result;
      if (!confirmed && typeof result === "object") result = "listening";
      if (await check({result}) === "stop") break;
      await delay(result === "error" ? 50000 : result === "listening" ? 0 : 9000);
    }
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
