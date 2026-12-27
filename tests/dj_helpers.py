"""Wait for DJ workers before restoring provider mocks."""

from time import monotonic, sleep

import pytest


def close_player(player):
    # In production close() cancels queued work without blocking the UI. Let
    # in-flight lookups finish before pytest restores the real providers.
    player.close()

    def idle():
        for workers in (player.workers, player.listings, player._sharing):
            with workers._lock:
                if workers._active:
                    return False
        return True

    deadline = monotonic() + 4
    while not idle():
        if monotonic() >= deadline:
            pytest.fail("DJ workers did not stop")
        sleep(.005)
