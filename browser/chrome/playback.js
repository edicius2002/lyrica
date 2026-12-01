// Chrome's audible flag lingers after a pause. Confirm that one media element
// in this document is advancing and let the worker independently check the tab.
(() => {
  const samples = new WeakMap();
  let lastWake = -Infinity;
  let monitorPlayback = false;

  function wakeWorker() {
    lastWake = performance.now();
    if (chrome.runtime.id) {
      chrome.runtime.sendMessage("playback-changed").then(audible => {
        if (typeof audible === "boolean") monitorPlayback = audible;
      }).catch(() => {});
    }
  }

  function isPlaying(media) {
    return !media.paused && !media.ended && !media.muted && media.volume > 0;
  }

  function advancing(media) {
    const now = performance.now();
    const position = media.currentTime;
    if (!isPlaying(media) || media.seeking || media.readyState < 3 || media.playbackRate !== 1 ||
        !Number.isFinite(position) || position < 0 || position > Number.MAX_SAFE_INTEGER) {
      samples.delete(media);
      return false;
    }
    const prior = samples.get(media);
    if (!prior || prior.source !== media.currentSrc || prior.page !== location.href ||
        now - prior.time > 2300) {
      samples.set(media, { source: media.currentSrc, page: location.href, position, time: now, advanced: -Infinity });
      return false;
    }
    const elapsed = now - prior.time;
    if (elapsed >= 80) {
      const delta = position - prior.position;
      if (delta < 0 || delta > elapsed / 1000 + 0.3) prior.advanced = -Infinity;
      else if (delta > 0.01) prior.advanced = now;
      prior.time = now;
      prior.position = position;
    }
    return now - prior.advanced < 1400;
  }

  function text(value) {
    const trimmed = (value || "").trim();
    // A default document title can be its URL. Keep locators out of metadata.
    return /(?::\/\/|\bwww\.|\b[\w.-]+\.[a-z]{2,}\/|^(?:blob|data|about):)/i.test(trimmed) ? "" : trimmed.slice(0, 256);
  }

  function measure() {
    monitorPlayback = true;
    const playing = Array.from(document.querySelectorAll("audio, video")).filter(isPlaying);
    if (playing.length !== 1 || !advancing(playing[0])) return null;
    const session = navigator.mediaSession;
    if (session?.playbackState === "paused") return null;
    const media = playing[0];
    const title = text(session?.metadata?.title) || text(document.title);
    if (!title) return null;
    return {
      title,
      artist: text(session?.metadata?.artist),
      position: media.currentTime,
      duration: media.duration > 0 && media.duration <= Number.MAX_SAFE_INTEGER ? media.duration : null
    };
  }

  chrome.runtime.onMessage.addListener((message, sender, respond) => {
    if (sender.id === chrome.runtime.id && message === "measure-playback") respond(measure());
  });

  for (const event of ["playing", "pause", "ended", "seeking", "waiting", "emptied", "volumechange", "ratechange"]) {
    document.addEventListener(event, ({ target }) => {
      if (target instanceof HTMLMediaElement) {
        samples.delete(target);
        wakeWorker();
      }
    }, true);
  }
  document.addEventListener("timeupdate", ({ target }) => {
    if (monitorPlayback && target instanceof HTMLMediaElement && isPlaying(target)) {
      advancing(target);
      if (performance.now() - lastWake >= 1200) wakeWorker();
    }
  }, true);
})();
