import logging
import math
from array import array
from bisect import bisect_left, insort
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)


class _Entity:
    __slots__ = (
        "last_timestamp", "last_value", "forecast",
        "model_errors", "naive_errors", "oldest", "ratio",
    )

    def __init__(self):
        self.last_timestamp = None
        self.last_value = None
        # the model's forecast for the step after last_timestamp
        self.forecast = None
        self.model_errors = array("d")
        self.naive_errors = array("d")
        self.oldest = 0
        self.ratio = None


class _OrderedRatios:
    """The ratios of all scored entities in ascending order, so the median costs nothing to read."""

    def __init__(self):
        self._ordered = []

    def __len__(self) -> int:
        return len(self._ordered)

    def replace(self, old: float | None, new: float | None) -> None:
        if old is not None:
            del self._ordered[bisect_left(self._ordered, old)]

        if new is not None:
            insort(self._ordered, new)

    def median(self) -> float | None:
        count = len(self._ordered)

        if not count:
            return None

        middle = count // 2

        if count % 2:
            return self._ordered[middle]

        return (self._ordered[middle - 1] + self._ordered[middle]) / 2


class ForecastMonitor:
    """
    Live quality of one stream's forecasts: the model against the naive
    forecast "next value = last value", on the readings where both can be
    scored.

    A reading is scored (a pair) only when the model forecast made for exactly
    its timestamp exists and the previous real reading of the entity is exactly
    one step older. A reading after a gap, an interpolated step in between or a
    first reading is never compared. The model's forecast is scored whether or
    not it was the one that was published.

    Every entity keeps its last `window` pairs and has
    ratio = sum of model errors / sum of naive errors once it has `min_pairs`
    pairs and the naive sum is not zero. The value of the stream is the median
    of the entity ratios, so a few large consumers do not decide it; below 1
    the model beats the naive forecast.

    The fallback is recommended when the stream ratio is above 1 + margin and
    the model is recommended again when it is below 1 - margin; in between
    nothing changes. A decision needs `min_entities` entities with a full
    window. The fallback is active only when it is also enabled. Scoring does
    not depend on which forecast is published, so switching cannot feed back
    into the ratio.

    observe() must be called from the thread that handles the readings, after
    the event of the reading was published; a repeated or older timestamp of
    an entity is ignored. `metrics` only ever receives finished numbers.
    """

    def __init__(
            self,
            stream: str,
            step: timedelta,
            window: int = 48,
            min_pairs: int = 24,
            min_entities: int = 10,
            margin: float = 0.10,
            fallback_enabled: bool = False,
            metrics=None,
    ):
        if window < 1:
            raise ValueError(f"window must be at least 1, got {window}")

        if not 1 <= min_pairs <= window:
            raise ValueError(f"min_pairs must be between 1 and window={window}, got {min_pairs}")

        if min_entities < 1:
            raise ValueError(f"min_entities must be at least 1, got {min_entities}")

        if not 0 <= margin < 1:
            raise ValueError(f"margin must be at least 0 and below 1, got {margin}")

        self.stream = stream
        self.step = step
        self.window = int(window)
        self.min_pairs = int(min_pairs)
        self.min_entities = int(min_entities)
        self.margin = float(margin)
        self.fallback_enabled = bool(fallback_enabled)

        self.recommended = False
        self.pairs_total = 0

        self._metrics = metrics
        self._entities: dict[str, _Entity] = {}
        self._ratios = _OrderedRatios()
        self._full_entities = 0

        # over the pairs that are in the windows now
        self._pairs = 0
        self._model_error_sum = 0.0
        self._naive_error_sum = 0.0

        self._publish()

    @classmethod
    def from_settings(cls, stream: str, step: timedelta, settings: dict | None, metrics=None, **defaults):
        """Builds the monitor from the "monitoring" section of an inference config."""

        settings = settings or {}
        names = ("window", "min_pairs", "min_entities", "margin", "fallback_enabled")

        return cls(
            stream,
            step,
            metrics=metrics,
            **{**defaults, **{name: settings[name] for name in names if name in settings}},
        )

    # ----------------------------
    # scoring
    # ----------------------------
    def observe(
            self,
            entity: str,
            timestamp: datetime,
            value: float,
            model_forecast: float | None,
    ) -> None:
        """
        entity, timestamp, value: the reading; model_forecast: what the model
        expects one step after it (None when it made no forecast).

        Never raises: the event of the reading is already out, and a failure
        here would make Kafka deliver the reading again.
        """
        try:
            self._observe(entity, timestamp, float(value), model_forecast)
        except Exception:
            logger.exception("Forecast monitor failed stream=%s entity=%s", self.stream, entity)

    def _observe(self, entity, timestamp, value, model_forecast) -> None:
        if not math.isfinite(value):
            return

        state = self._entities.get(entity)

        if state is None:
            state = self._entities[entity] = _Entity()
        elif timestamp <= state.last_timestamp:
            return

        pair = None

        if state.forecast is not None and timestamp - state.last_timestamp == self.step:
            pair = abs(value - state.forecast), abs(value - state.last_value)

        # The reading is taken over before anything else can fail, so that it
        # can never be scored a second time.
        state.last_timestamp = timestamp
        state.last_value = value
        state.forecast = None

        if model_forecast is not None and math.isfinite(model_forecast):
            state.forecast = float(model_forecast)

        if pair is not None:
            self._record(state, *pair)

    def _record(self, state: _Entity, model_error: float, naive_error: float) -> None:
        was_complete = state.ratio is not None and len(state.model_errors) == self.window

        if len(state.model_errors) < self.window:
            state.model_errors.append(model_error)
            state.naive_errors.append(naive_error)
            self._pairs += 1
        else:
            self._model_error_sum -= state.model_errors[state.oldest]
            self._naive_error_sum -= state.naive_errors[state.oldest]
            state.model_errors[state.oldest] = model_error
            state.naive_errors[state.oldest] = naive_error
            state.oldest = (state.oldest + 1) % self.window

        self._model_error_sum += model_error
        self._naive_error_sum += naive_error
        self.pairs_total += 1

        naive_sum = sum(state.naive_errors)
        ratio = None

        if len(state.model_errors) >= self.min_pairs and naive_sum > 0:
            ratio = sum(state.model_errors) / naive_sum

        self._ratios.replace(state.ratio, ratio)
        state.ratio = ratio

        is_complete = ratio is not None and len(state.model_errors) == self.window
        self._full_entities += is_complete - was_complete

        self._decide()

        if self._metrics is not None:
            self._metrics.pair_recorded()

        self._publish()

    def snapshot(self) -> dict:
        """The numbers that are exported; None where there is nothing to say yet."""

        return {
            "model_mae": max(0.0, self._model_error_sum) / self._pairs if self._pairs else None,
            "naive_mae": max(0.0, self._naive_error_sum) / self._pairs if self._pairs else None,
            "error_ratio": self._ratios.median(),
            "entities_scored": len(self._ratios),
            "fallback_active": int(self.fallback_active),
            "fallback_recommended": int(self.recommended),
        }

    def _publish(self) -> None:
        if self._metrics is not None:
            self._metrics.update(self.snapshot())

    # ----------------------------
    # recommendation
    # ----------------------------
    @property
    def fallback_active(self) -> bool:
        return self.fallback_enabled and self.recommended

    def _decide(self) -> None:
        ratio = self._ratios.median()

        if ratio is None or self._full_entities < self.min_entities:
            return

        if not self.recommended and ratio > 1 + self.margin:
            self.recommended = True
        elif self.recommended and ratio < 1 - self.margin:
            self.recommended = False
        else:
            return

        logger.warning(
            "Forecast fallback %s stream=%s error_ratio=%.3f entities=%s fallback_enabled=%s: publishing the %s forecast",
            "recommended" if self.recommended else "no longer recommended",
            self.stream,
            ratio,
            len(self._ratios),
            self.fallback_enabled,
            "naive" if self.fallback_active else "model",
        )
