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

  function urlOf(value) {
    if (!value) return null;
    try {
      const url = new URL(value);
      return url.protocol === "https:" && !url.port ? url : null;
    } catch {
      return null;
    }
  }

  function videoId(url) {
    if (!url || !["www.youtube.com", "youtube.com", "music.youtube.com"].includes(url.hostname)) return "";
    const id = url.pathname === "/watch" ? url.searchParams.get("v") :
      url.pathname.match(/^\/(?:shorts|live)\/([\w-]+)\/?$/)?.[1];
    return /^[\w-]{11}$/.test(id || "") ? id : "";
  }

  function playingId(media, metadata) {
    const page = urlOf(location.href);
    if (!page) return "";
    const video = videoId(page);
    if (video) {
      const player = media.closest(".html5-video-player");
      if (!player || player.matches(".ad-showing, .ad-interrupting")) return "";
      // Navigation can change the address before the old video has stopped.
      const evidence = [];
      const watch = player.closest?.("ytd-watch-flexy[video-id]");
      const watchId = watch?.getAttribute("video-id");
      if (watchId) evidence.push(watchId);
      const playerLink = videoId(urlOf(player.querySelector("a.ytp-title-link")?.href));
      if (playerLink) evidence.push(playerLink);
      for (const image of metadata?.artwork || []) {
        const url = urlOf(image.src);
        if (url && /^(?:i\d*\.ytimg\.com|img\.youtube\.com)$/.test(url.hostname)) {
          const id = url.pathname.match(/^\/(?:vi|vi_webp)\/([\w-]{11})\//)?.[1];
          if (id) evidence.push(id);
        }
      }
      return evidence.length && evidence.every(id => id === video) ? video : "";
    }
    if (page.hostname === "open.spotify.com" && metadata?.title) {
      // This widget follows the current track, even while browsing a playlist or another album.
      const link = document.querySelector('[data-testid="now-playing-widget"] a[data-testid="context-item-link"]');
      if (link?.textContent.trim() !== metadata.title.trim()) return "";
      const url = urlOf(link.href);
      return url?.hostname === page.hostname ?
        url.pathname.match(/^\/(?:intl-[a-z-]+\/)?track\/([a-zA-Z0-9]{22})\/?$/)?.[1] || "" : "";
    }
    if (["soundcloud.com", "www.soundcloud.com"].includes(page.hostname)) {
      const url = urlOf(media.currentSrc);
      if (url && ["api.soundcloud.com", "api-v2.soundcloud.com"].includes(url.hostname)) {
        const id = url.pathname.match(/^\/tracks\/([1-9]\d{0,19})\/stream\/?$/)?.[1];
        if (id) return id;
      }
      // The player can keep the previous track going as the user browses.
      // The public page supplies a numeric app link; bind it to the active
      // player's permalink and title before treating it as the playing track.
      const link = document.querySelector("a.playbackSoundBadge__titleLink");
      const name = (link?.querySelector('[aria-hidden="true"]') || link)?.textContent.trim();
      const current = urlOf(link?.href);
      const canonical = urlOf(document.querySelector('link[rel="canonical"]')?.href);
      if (!metadata?.title || name !== metadata.title.trim() || !current || !canonical ||
          current.origin !== page.origin || canonical.origin !== page.origin ||
          current.pathname !== page.pathname || canonical.pathname !== page.pathname) return "";
      return document.querySelector('meta[property="al:ios:url"]')?.content
        .match(/^soundcloud:\/\/sounds:([1-9]\d{0,19})$/)?.[1] || "";
    }
    if (["instagram.com", "www.instagram.com"].includes(page.hostname)) {
      const id = page.pathname.match(/^\/reel\/([\w-]{5,32})\/?$/)?.[1];
      const article = id && media.closest("article");
      if (article) {
        const timeLink = urlOf(article.querySelector("a[href] time")?.closest("a")?.href);
        if (timeLink?.origin === page.origin && timeLink.pathname === page.pathname) return id;
      }
    }
    return "";
  }

  function videoDescription(media, id) {
    // Confine the scan to this video's own description, even during SPA navigation.
    const watch = media.closest("ytd-watch-flexy[video-id]");
    if (watch?.getAttribute?.("video-id") !== id) return;
    const description = watch.querySelector("#description-inline-expander #attributed-description-text")
      || watch.querySelector("#description-inline-expander #description-text");
    return description?.textContent?.slice(0, 24000);
  }

  function timedDescription(media, description) {
    if (!description) return;
    const rows = [];
    let credits = 0;
    for (const raw of description.split(/\r?\n/)) {
      const line = raw.trim().replace(/^(?:\d+[.)]|[-*\u2022\u25b6])\s*/, "");
      const match = line.match(/^\[?((?:\d{1,2}:)?\d{1,3}:[0-5]\d)\]?\s+(.+)$/);
      if (!match) continue;
      const seconds = match[1].split(":").reduce((total, part) => total * 60 + Number(part), 0);
      if (seconds >= media.duration || rows.length >= 200) continue;
      const label = text(match[2]).replace(/^[-|\u2013\u2014]\s*/, "");
      const credit = /^.+\s+[-|\u2013\u2014/]\s+.+$/.test(label) && !label.includes("@");
      if (credit) credits++;
      rows.push(match[1] + " " + (credit ? label : "ID - ID"));
    }
    const result = rows.join("\n");
    return credits >= 3 && result.length <= 12000 ? result : undefined;
  }

  function chapters(media, metadata, description) {
    // Prefer structured player chapters. Do not read captions or comments.
    let rows = metadata?.chapterInfo;
    if (!rows?.length) {
      rows = Array.from(media.textTracks || []).find(t => t.kind === "chapters")?.cues;
    }
    if (!rows || rows.length < 3 || rows.length > 200) return timedDescription(media, description);
    const lines = [];
    for (const row of rows) {
      if (!Number.isFinite(row.startTime) || row.startTime < 0 || row.startTime >= media.duration) return;
      const at = Math.floor(row.startTime);
      const credit = row.artist && row.title ? row.artist + " - " + row.title : row.title;
      const label = text(credit || row.text || "").replace(/\s+/g, " ");
      lines.push(Math.floor(at / 60) + ":" + String(at % 60).padStart(2, "0") + " " + (label || "ID - ID"));
    }
    const result = lines.join("\n");
    if (lines.filter(l => /\s[-|\u2013\u2014/]\s/.test(l)).length < 3) {
      return timedDescription(media, description) || (result.length <= 12000 ? result : undefined);
    }
    return result.length <= 12000 ? result : undefined;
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
    // A track reference is confirmed only after two reads of the same advancing
    // element, page and stream. Replacing the stream or seeking resets its sample.
    const sample = samples.get(media);
    const id = playingId(media, session?.metadata);
    if (sample.id !== id) {
      sample.id = id;
      sample.idPosition = media.currentTime;
    }
    const confirmed = media.currentTime > sample.idPosition + 0.01 ? id : "";
    const checkSet = confirmed && videoId(urlOf(location.href)) &&
      Number.isFinite(media.duration) && media.duration >= 300;
    const description = checkSet ? videoDescription(media, confirmed) : undefined;
    return {
      title,
      artist: text(session?.metadata?.artist),
      page: location.href,
      external_id: confirmed,
      chapters: checkSet ? chapters(media, session?.metadata, description) : undefined,
      dj_set: /(?:^|\s)#(?:set|djset|djmix|liveset|fullset)\b/i.test(description || "") || undefined,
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
