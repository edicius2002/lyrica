# Library transfers in Lyrica 0.3.0

The desktop displays cached lyrics immediately. A remote request can deliver
lyrics and timing information before the image, even for an already complete
recording. A player switching tracks can cancel the pending image request
before it starts. A request already in flight can still finish and populate
the cache for the original recording.

## Protocol 1

- `GET /v1/info` advertises `separate-cover`. Send `X-Lyrica-Cover: separate`
  on `POST /v1/resolve`, `POST /v1/refresh` and `GET /v1/jobs/<ticket>`.
  The header is optional on each request. It works alongside `Prefer: wait=1`.
- A ready answer with artwork contains `cover: null` and `cover_hash`, the
  lowercase SHA-256 digest of the selected image bytes. Without an image,
  the hash is absent. The database can answer without reading the image BLOB.
- `GET /v1/covers/<digest>` uses the same authentication and library identity
  checks as the other routes. It returns a JSON object with the base64
  `cover` field or HTTP 404 for an unknown digest. The client verifies the
  decoded bytes before saving them. No external image URLs are followed.
- JSON responses of at least 1024 bytes use gzip when the client advertises
  `gzip` in `Accept-Encoding`. For timing comparisons, compare the encoded
  `Content-Length` and measure through response decoding. Use an existing
  completed ticket with and without the separate-cover header.
- Older services ignore the new header. Older clients receive the original
  inline cover. Switching representations can trigger a one-time refresh
  because the visible content version includes the cover representation.

## Cache and recovery

An unmodified answer still returns the short `unchanged` response. If other
fields change while the cover stays the same, the desktop reuses a matching
image from the previous local answer or a provider preview. A newly downloaded
image is stored with its complete answer under the same desktop cache budget.

The client leaves an existing complete cache entry in place if the new cover
cannot be fetched or verified. For a new recording, it can retain usable
lyrics without a cover and clear the content version to force another full
response on refresh. This fallback requests a retry within 30 seconds. The
watch loop also uses its ordinary network backoff while the track stays active.

See the [Pi operations guide](pi-library.md) for deployment and rollback.
