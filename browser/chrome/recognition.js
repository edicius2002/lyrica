// Only an explicit click can acquire a stream. Keep one video bound for its lifetime.
let binding = null;

function videoOf(tab) {
  if (!tab || tab.incognito || siteOf(tab.url) !== "YouTube") return "";
  const u = new URL(tab.url);
  const id = u.pathname === "/watch" && u.searchParams.get("v");
  return id && /^[\w-]{11}$/.test(id) ? id : "";
}

function badge(tabId, text, title) {
  chrome.action.setBadgeText({tabId, text}).catch(() => {});
  chrome.action.setTitle({tabId, title}).catch(() => {});
}

async function stopListening(active, reason = "") {
  if (!active || active !== binding) return;
  binding = null;
  badge(active.id, reason ? "!" : "", reason || "Identificar canciones de este video con Shazam");
  await chrome.offscreen.closeDocument().catch(() => {});
  invalidate();
}

async function captureTab(all) {
  const active = binding;
  if (!active || all.some(t => t.id === active.id)) return;
  const tab = await chrome.tabs.get(active.id).catch(() => null);
  if (active === binding && videoOf(tab) === active.video) all.push(tab);
}

function observeClock(active, position) {
  const now = Date.now();
  if (active.clock && Math.abs(position - active.clock.position -
      (now - active.clock.now) / 1000) > 1.5) {
    active.result = "listening";
    active.afterSeek = position;
  }
  active.clock = {position, now};
}

function attachRecognition(tab, data) {
  if (!binding || tab.id !== binding.id || data.external_id !== binding.video) return;
  observeClock(binding, data.position);
  const found = binding.result;
  if (typeof found === "object" && (data.position < found.at || data.position >= found.at + 38)) {
    binding.result = "listening";
  }
  data.recognition = binding.result;
}

async function toggle(tab) {
  const video = videoOf(tab);
  if (!video) {
    badge(tab.id, "?", "Abre un video de YouTube para identificar la canción");
    return;
  }
  const previous = binding;
  if (previous) {
    await stopListening(previous);
    if (previous.id === tab.id) return;
  }
  const active = {id: tab.id, video, result: "listening", token: crypto.randomUUID()};
  binding = active;
  try {
    const contexts = await chrome.runtime.getContexts({contextTypes: ["OFFSCREEN_DOCUMENT"]});
    if (contexts.length) await chrome.offscreen.closeDocument();
    await chrome.offscreen.createDocument({
      url: "listen.html", reasons: ["USER_MEDIA"],
      justification: "Crear huellas locales del video elegido y mantener su reproducción."
    });
    if (binding !== active) return;
    const current = await chrome.tabs.get(tab.id);
    if (videoOf(current) !== video || !current.active) return stopListening(active);
    const streamId = await chrome.tabCapture.getMediaStreamId({targetTabId: tab.id});
    if (binding !== active) return;
    const ok = await chrome.runtime.sendMessage({to: "listener", token: active.token, streamId});
    if (!ok) throw Error("stream");
    if (binding !== active) return;
    badge(tab.id, "DJ", "Identificando con Shazam · pulsa para detener");
    invalidate();
  } catch {
    await stopListening(active, "No se pudo iniciar. Recarga la pestaña de YouTube y vuelve a pulsar.");
  }
}

chrome.action.onClicked.addListener(toggle);
chrome.tabs.onUpdated.addListener((id, change, tab) => {
  if (binding?.id === id && (change.status === "loading" ||
      ("url" in change && videoOf(tab) !== binding.video))) stopListening(binding);
});
chrome.tabs.onRemoved.addListener(id => { if (binding?.id === id) stopListening(binding); });
chrome.tabs.onReplaced.addListener((_, id) => { if (binding?.id === id) stopListening(binding); });

async function checkpoint(message) {
  const active = binding;
  if (!active || message.token !== active.token) return "stop";
  if (message.ended) {
    await stopListening(active);
    return "stop";
  }
  const tab = await chrome.tabs.get(active.id).catch(() => null);
  if (videoOf(tab) !== active.video || tab.mutedInfo?.muted) {
    await stopListening(active);
    return "stop";
  }
  const data = await readTab(tab);
  if (active !== binding) return "stop";
  if (data?.external_id !== active.video || !Number.isFinite(data.duration)) return null;
  observeClock(active, data.position);
  if (message.result) {
    const result = message.result;
    if (Number.isFinite(message.expected) && Math.abs(data.position - message.expected) > 1) {
      active.result = "listening";
      invalidate();
      return null;
    }
    if (result.first && active.afterSeek !== undefined && result.first[0] < active.afterSeek - 1) {
      return null;
    }
    if (typeof result !== "object" || (data.position >= result.at && data.position < result.at + 30)) {
      active.result = result;
      const hit = typeof result === "object" && !result.candidate;
      const error = result === "error";
      const status = result === "listening" || result.candidate ? "Verificando..." : "Sin coincidencia";
      badge(tab.id, hit ? "OK" : error ? "!" : "DJ",
        (hit ? result.artist + " — " + result.title : error ? "Shazam no disponible" : status) +
          " · pulsa para detener");
      invalidate();
    }
  }
  return data.position;
}

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (sender.url !== chrome.runtime.getURL("listen.html") || message?.to !== "worker") return;
  checkpoint(message).then(respond, () => respond("stop"));
  return true;
});
