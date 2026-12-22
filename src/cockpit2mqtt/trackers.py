"""Derived states that need memory across frames: stale stream and player death.

Both follow the rules of StarDeck, CIG's Stream Deck plugin
(github.com/cig-oss/sc-stardeck-plugin, crates/sc-streamdeck/src/stale.rs and life.rs).
"""

from __future__ import annotations

STALE_AFTER = 5.0  # seconds without a new frame number while in play
DEAD_TIMEOUT = 30.0  # forget a death after this long, as StarDeck does


class StaleTracker:
    """A frame number that holds still for STALE_AFTER seconds is a frozen stream.

    The game re-sends its last frame while it builds no new one, so frames can keep
    arriving while the data is old. Only counts while in play (in game, menu closed).
    """

    def __init__(self) -> None:
        self._seq: int | None = None
        self._since = 0.0
        self.stale = False

    def reset(self) -> None:
        self._seq = None
        self.stale = False

    def observe(self, sequence: int | None, in_play: bool, now: float) -> bool:
        if not in_play:
            self.reset()
            return False
        if sequence is None or sequence != self._seq:
            self._seq, self._since = sequence, now
            self.stale = False
        elif now - self._since >= STALE_AFTER:
            self.stale = True
        return self.stale

    def tick(self, in_play: bool, now: float) -> bool:
        """Call when no frame arrived; marks the stream stale after STALE_AFTER."""
        if in_play and self._seq is not None and now - self._since >= STALE_AFTER:
            self.stale = True
        return self.stale


class LifeTracker:
    """Dead from a death event or health falling to zero; alive again on (re)spawn,
    health above zero, leaving play, or after DEAD_TIMEOUT."""

    def __init__(self) -> None:
        self._dead_since: float | None = None
        self._health_was_zero = False

    @property
    def dead(self) -> bool:
        return self._dead_since is not None

    def observe(self, events: list[str], health: float | None, live: bool, now: float) -> bool:
        for ev in events:
            if ev == "dead":
                self._dead_since = now
            elif ev in ("spawn", "respawn"):
                self._dead_since = None
        if not live:
            self._dead_since = None
            self._health_was_zero = False
        elif health is not None:
            zero = health <= 0
            if zero and not self._health_was_zero:
                if self._dead_since is None:
                    self._dead_since = now
            elif not zero and self._health_was_zero:
                self._dead_since = None
            self._health_was_zero = zero
        if self._dead_since is not None and now - self._dead_since >= DEAD_TIMEOUT:
            self._dead_since = None
        return self.dead
