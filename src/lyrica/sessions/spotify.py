"""Confirm a desktop Spotify observation across independent Windows publications."""

from dataclasses import dataclass, replace
from uuid import uuid4

from lyrica.library.contract import SPOTIFY_DURATION_TOLERANCE_S
from lyrica.sessions.base import Snapshot


def _metadata(s: Snapshot) -> tuple:
    return s.app, s.artist, s.title, s.album, s.track_number


def _different_duration(a: float, b: float) -> bool:
    return (a > 0) != (b > 0) or abs(a - b) > SPOTIFY_DURATION_TOLERANCE_S


def _new_timeline(sample: Snapshot, outgoing: Snapshot) -> bool:
    """Ordinary advancement of the outgoing track's clock is insufficient."""
    if not sample.updated_at or (outgoing.updated_at and sample.updated_at <= outgoing.updated_at):
        return False
    if _different_duration(sample.duration, outgoing.duration):
        return True
    if not outgoing.updated_at:
        return False
    elapsed = (sample.updated_at - outgoing.updated_at).total_seconds()
    expected = outgoing.position + (elapsed * outgoing.playback_rate if outgoing.playing else 0.0)
    # Equal-length tracks can still publish an independently timestamped reset.
    return sample.position + 1 < outgoing.position or (sample.position == 0 and expected > 1)


@dataclass
class SpotifyObservation:
    last: Snapshot
    outgoing: Snapshot | None
    awaiting_media: bool
    observation_id: str
    confirmed_duration: float = 0

    def has_timeline(self, sample: Snapshot) -> bool:
        return self.outgoing is None or _new_timeline(sample, self.outgoing)

    @classmethod
    def observe(cls, sample: Snapshot, previous: "SpotifyObservation | None",
                media_event: bool, uninterrupted: bool, *, restarted: bool) -> "SpotifyObservation":
        if previous is None:
            return cls(sample, None, False, uuid4().hex)
        last = previous.last
        if _metadata(last) != _metadata(sample):
            # In timeline-first order, last is the mixed old-title/new-duration
            # sample. Compare the new title against the timeline preceding it.
            if previous.awaiting_media:
                outgoing = previous.outgoing
            elif (previous.outgoing and not previous.confirmed_duration
                  and not previous.has_timeline(last)):
                # An intermediate title had no matching timeline. The first
                # timeline seen with the next title could still belong to it.
                outgoing = sample
            else:
                outgoing = last
            return cls(sample, outgoing, False, uuid4().hex)

        duration_changed = _different_duration(previous.confirmed_duration or last.duration,
                                               sample.duration)
        if duration_changed and (previous.confirmed_duration or previous.awaiting_media
                                 or (last.duration > 0 and previous.has_timeline(last))):
            # Windows can batch an outgoing media notice with the incoming
            # clock. Only a subsequent media publication can corroborate an
            # unchanged title against this new duration.
            return cls(sample, last, True, uuid4().hex)

        if restarted:
            # Reopening the same song needs a new occurrence for user edits.
            # A known outgoing timeline stays suspect across session gaps.
            outgoing = None if previous.confirmed_duration else previous.outgoing
            return cls(sample, outgoing, previous.awaiting_media and not media_event, uuid4().hex)
        if media_event:
            previous.awaiting_media = False
        valid = (sample.duration > 0 and 0 <= sample.position <= sample.duration
                 and sample.updated_at is not None)
        if (not previous.confirmed_duration and not duration_changed and valid and uninterrupted
                and not previous.awaiting_media and previous.has_timeline(sample)):
            previous.confirmed_duration = sample.duration
        previous.last = sample
        return previous

    def snapshot(self) -> Snapshot:
        return replace(self.last, library_pending=not self.confirmed_duration,
                       observation_id=self.observation_id,
                       duration=self.confirmed_duration or self.last.duration)
