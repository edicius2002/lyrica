import { DecodedSignature } from "./vendor/shazamio-core/shazamio-core.mjs";

export function signature(pcm, rate) {
  let power = 0;
  for (const value of pcm) power += value * value;
  if (!(power / pcm.length > 1e-8)) return null;
  const encoded = DecodedSignature.new(pcm, rate, 1);
  try {
    return {uri: encoded.uri, samplems: encoded.samplems};
  } finally {
    encoded.free();
  }
}

// Require two independent ten-second windows with consistent recording clocks.
export function consistent(previous, next) {
  if (!previous || typeof previous !== "object" || !next || typeof next !== "object") return false;
  const elapsed = next.at - previous.at;
  return previous.artist === next.artist && previous.title === next.title &&
    elapsed >= 9 && elapsed <= 32 && Math.abs(next.offset - previous.offset - elapsed) <=
      0.65 + 0.12 * elapsed;
}

export async function identify(sig, at) {
  const uuid = () => crypto.randomUUID().toUpperCase();
  const url = "https://amp.shazam.com/discovery/v5/en/US/iphone/-/tag/" +
    uuid() + "/" + uuid() + "?sync=true&webv3=true&sampling=true&shazamapiversion=v3";
  const response = await fetch(url, {
    method: "POST", credentials: "omit", cache: "no-store", redirect: "error",
    referrerPolicy: "no-referrer", signal: AbortSignal.timeout(8000),
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({signature: {uri: sig.uri, samplems: sig.samplems},
      timestamp: Date.now(), timezone: "UTC", context: {}, geolocation: {}})
  });
  if (!response.ok) throw Error("Shazam " + response.status);
  const {matches, track} = await response.json();
  const hit = matches?.[0];
  const clean = value => typeof value === "string" && !value.includes("://") &&
    value.length <= 200 && value.trim();
  const artist = clean(track?.subtitle);
  const title = clean(track?.title);
  if (!hit || !artist || !title || !Number.isFinite(hit.offset) || hit.offset < 0 ||
      hit.offset > 86400 || Math.abs(hit.timeskew || 0) > 0.12) return "miss";
  return {artist, title, at, offset: hit.offset};
}

// One network request at a time. While awaiting the first response, sample
// the next independent window locally. A miss can still leave a valid window.
export async function scan({read, lookup, publish, delay, running}) {
  let previous, pending;
  while (running()) {
    const sample = await (pending || read());
    pending = undefined;
    if (sample === "stop") break;
    if (!sample) {
      previous = undefined;
      await delay(1500);
      continue;
    }
    const {sig, at} = sample;
    let match = "miss";
    if (sig) {
      const response = lookup(sig, at).catch(() => "error");
      if (!previous) pending = read().catch(() => null);
      match = await response;
    }
    // Start backing off as soon as the failure arrives. The speculative read
    // can finish locally during the cooldown, but never goes to the service.
    const cooldown = match === "error" ? delay(50000) : null;
    const paired = consistent(previous, match);
    const hit = match && typeof match === "object";
    const result = !hit ? match : paired
      ? {...match, first: [previous.at, previous.offset]}
      : {...match, candidate: true};
    const accepted = await publish(result, sample);
    if (accepted === "stop") break;
    previous = accepted && hit ? match : undefined;
    if (!previous || paired) {
      if (!(accepted && match === "miss")) {
        if (pending && await pending === "stop") break;
        pending = undefined;
      }
      await (cooldown ?? delay(paired ? 9000 : 1200));
    }
  }
}
