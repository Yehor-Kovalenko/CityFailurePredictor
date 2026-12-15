import math
from datetime import timezone

SLOTS_PER_DAY = 48


class TypicalProfile:
    """
    What a household typically uses in each half hour of the day: an
    exponentially weighted mean of its readings per slot (48 slots, UTC), and
    how many readings it is made of.

    The first 1 / smoothing readings of a slot are averaged with equal weights,
    so the first day does not dominate; after that every new day moves the
    mean by `smoothing` of the difference.

    A reading that is not newer than the last one of its household is ignored,
    so a retried or redelivered reading is counted once.
    """

    def __init__(self, smoothing: float = 0.1):
        if not 0 < smoothing <= 1:
            raise ValueError(f"smoothing must be in (0, 1], got {smoothing}")

        self.smoothing = smoothing
        self._means: dict[str, list] = {}
        self._samples: dict[str, list] = {}
        self._last_timestamp = {}

    @staticmethod
    def slot(timestamp) -> int:
        if timestamp.tzinfo is not None:
            timestamp = timestamp.astimezone(timezone.utc)

        return (timestamp.hour * 60 + timestamp.minute) // (24 * 60 // SLOTS_PER_DAY)

    def update(self, household_id: str, timestamp, kwh: float) -> None:
        last = self._last_timestamp.get(household_id)

        if (last is not None and timestamp <= last) or not math.isfinite(kwh) or kwh < 0:
            return

        self._last_timestamp[household_id] = timestamp

        means = self._means.setdefault(household_id, [0.0] * SLOTS_PER_DAY)
        samples = self._samples.setdefault(household_id, [0] * SLOTS_PER_DAY)
        slot = self.slot(timestamp)

        samples[slot] += 1
        means[slot] += max(self.smoothing, 1 / samples[slot]) * (kwh - means[slot])

    def typical(self, household_id: str, timestamp) -> tuple[float | None, int]:
        """Typical kWh of the half hour `timestamp` falls into, and the number of readings behind it."""

        samples = self._samples.get(household_id)
        slot = self.slot(timestamp)

        if not samples or not samples[slot]:
            return None, 0

        return self._means[household_id][slot], samples[slot]
