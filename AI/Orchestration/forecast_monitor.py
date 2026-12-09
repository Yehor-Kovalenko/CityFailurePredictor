import logging
import math
from array import array
from bisect import bisect_left, insort
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

FALLBACK_MODEL_TYPE = "persistence-fallback"
FALLBACK_MODEL_VERSION = "naive"

# key of a naive forecast under which observe() finds the half-width of its interval
HALF_WIDTH = "fallback_half_width"

INTERVAL_LEVEL = 0.95
# half-width of a 95 % interval in standard deviations of a normal distribution
INTERVAL_Z = 1.96

# An entity whose newest reading is this many windows older than the reading
# that is being handled has stopped reporting and is forgotten.
STALE_WINDOWS = 2


class _Entity:
    __slots__ = (
        "last_timestamp", "last_value", "forecast", "half_width",
        "model_errors", "naive_errors", "oldest", "ratio",
    )

    def __init__(self):
        self.last_timestamp = None
        self.last_value = None
        # the model's forecast for the step after last_timestamp
        self.forecast = None
        # half-width of the naive forecast that was published for that step; None when it was the model's
        self.half_width = None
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
    the model beats the naive forecast. An entity that has not reported for
    STALE_WINDOWS windows is forgotten, so the median is that of the entities
    that still report and the memory does not grow with those that left.

    The fallback is recommended when the stream ratio is above 1 + margin and
    the model is recommended again when it is below 1 - margin; in between
    nothing changes. A decision needs `min_entities` entities with a full
    window, and the ratio has to stay beyond the bound for `hold_windows`
    windows of the stream: the ratio of a one-day window swings with the week,
    and the margin alone let it cross both bounds again and again. Two changes
    are therefore never closer than the hold. The hold is counted in steps of
    the stream (a pair of one of n scored entities is 1/n of a step), not on
    the clock and not in pairs, so neither a replay that runs fast nor
    entities that join or leave shorten it.

    The fallback is active only when it is also enabled; then the naive
    forecast is published, with a 95 % interval from the entity's own naive
    errors. Scoring does not depend on which forecast is published, so
    switching cannot feed back into the ratio.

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
            hold_windows: float = 7,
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

        if hold_windows < 0:
            raise ValueError(f"hold_windows must not be negative, got {hold_windows}")

        self.stream = stream
        self.step = step
        self.window = int(window)
        self.min_pairs = int(min_pairs)
        self.min_entities = int(min_entities)
        self.margin = float(margin)
        self.hold_windows = hold_windows
        self.fallback_enabled = bool(fallback_enabled)

        self.recommended = False
        self.pairs_total = 0

        self._metrics = metrics
        self._entities: dict[str, _Entity] = {}
        self._ratios = _OrderedRatios()
        self._full_entities = 0
        self._stale_after = STALE_WINDOWS * self.window * step
        # steps of the stream for which the ratio has been beyond the bound that would change the recommendation
        self._beyond_steps = 0.0

        # over the pairs that are in the windows now
        self._pairs = 0
        self._model_error_sum = 0.0
        self._naive_error_sum = 0.0

        self._publish()

    @classmethod
    def from_settings(cls, stream: str, step: timedelta, settings: dict | None, metrics=None, **defaults):
        """Builds the monitor from the "monitoring" section of an inference config."""

        settings = settings or {}
        names = ("window", "min_pairs", "min_entities", "margin", "hold_windows", "fallback_enabled")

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
            published: dict | None = None,
    ) -> None:
        """
        entity, timestamp, value: the reading; model_forecast: what the model
        expects one step after it (None when it made no forecast); published:
        what forecast_to_publish() returned for the reading.

        Never raises: the event of the reading is already out, and a failure
        here would make Kafka deliver the reading again.
        """
        try:
            self._observe(entity, timestamp, float(value), model_forecast, (published or {}).get(HALF_WIDTH))
        except Exception:
            logger.exception("Forecast monitor failed stream=%s entity=%s", self.stream, entity)

    def _observe(self, entity, timestamp, value, model_forecast, half_width) -> None:
        if not math.isfinite(value):
            return

        state = self._entities.pop(entity, None)

        if state is None:
            state = _Entity()
        elif timestamp <= state.last_timestamp:
            self._entities[entity] = state
            return

        # the entity with the newest reading is the last one in the dict
        self._entities[entity] = state

        pair = None

        if state.forecast is not None and timestamp - state.last_timestamp == self.step:
            pair = abs(value - state.forecast), abs(value - state.last_value)

        # The reading is taken over before anything else can fail, so that it
        # can never be scored a second time.
        state.last_timestamp = timestamp
        state.last_value = value
        state.half_width = half_width
        state.forecast = None

        if model_forecast is not None and math.isfinite(model_forecast):
            state.forecast = float(model_forecast)

        forgotten = self._forget_stale(timestamp)

        if pair is not None and math.isfinite(pair[0]) and math.isfinite(pair[1]):
            self._record(state, *pair)
        elif forgotten:
            self._publish()

    def _forget_stale(self, timestamp) -> bool:
        forgotten = False

        while True:
            entity, state = next(iter(self._entities.items()))

            if timestamp - state.last_timestamp <= self._stale_after:
                return forgotten

            del self._entities[entity]
            forgotten = True

            self._full_entities -= state.ratio is not None and len(state.model_errors) == self.window
            self._ratios.replace(state.ratio, None)
            self._pairs -= len(state.model_errors)
            self._model_error_sum -= sum(state.model_errors)
            self._naive_error_sum -= sum(state.naive_errors)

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

            if not math.isfinite(ratio):
                ratio = None

        self._ratios.replace(state.ratio, ratio)
        state.ratio = ratio

        is_complete = ratio is not None and len(state.model_errors) == self.window
        self._full_entities += is_complete - was_complete

        self._decide(scored=ratio is not None)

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

    def forecast_to_publish(self, entity: str, timestamp: datetime, value: float, model_result: dict) -> dict:
        """
        What is published for the step after the reading: `model_result`
        itself, or the naive forecast while the fallback is active and an
        interval can be given for it. The same reading again (redelivery) gets
        the forecaster and the interval it got the first time, also when the
        stream has switched or the entity's errors have changed since.
        """
        if not self.fallback_enabled:
            return model_result

        state = self._entities.get(entity)

        if state is not None and state.last_timestamp == timestamp:
            if state.half_width is None:
                return model_result

            return self._naive_result(value, model_result, state.half_width)

        if not self.recommended:
            return model_result

        return self.naive_forecast(entity, value, model_result) or model_result

    def _decide(self, scored: bool) -> None:
        ratio = self._ratios.median()

        enough = ratio is not None and self._full_entities >= self.min_entities

        if not enough or not (ratio < 1 - self.margin if self.recommended else ratio > 1 + self.margin):
            self._beyond_steps = 0.0
            return

        if scored:
            self._beyond_steps += 1 / len(self._ratios)

        if self._beyond_steps < self.hold_windows * self.window - 1e-9:
            return

        self.recommended = not self.recommended
        self._beyond_steps = 0.0

        logger.warning(
            "Forecast fallback %s stream=%s error_ratio=%.3f entities=%s fallback_enabled=%s: publishing the %s forecast",
            "recommended" if self.recommended else "no longer recommended",
            self.stream,
            ratio,
            len(self._ratios),
            self.fallback_enabled,
            "naive" if self.fallback_active else "model",
        )

    # ----------------------------
    # naive forecast
    # ----------------------------
    def naive_forecast(self, entity: str, value: float, model_result: dict) -> dict | None:
        """
        The forecast "next value = this reading" in the shape of the model's
        result, or None when no 95 % interval can be given for it (then the
        model's forecast has to be published).

        The interval is the reading +/- the 95 % quantile of the entity's own
        naive errors. While the window is too short for that quantile it is
        the wider of the largest own error so far and the model's interval.

        The standard deviation, which the traffic cold-start rule divides by,
        stays the model's: errors of both forecasts are of one size, and a
        spread taken from the interval would grow with every jam and hide the
        next one. Only without it the spread is derived from the interval.
        """
        uncertainty = model_result.get("uncertainty") or {}
        state = self._entities.get(entity)

        half_width = self._naive_half_width(
            state.naive_errors if state else (),
            _finite(_half_width(uncertainty)),
        )

        if half_width is None:
            return None

        return self._naive_result(value, model_result, half_width)

    @staticmethod
    def _naive_result(value: float, model_result: dict, half_width: float) -> dict:
        value = float(value)

        return {
            **model_result,
            "model_type": FALLBACK_MODEL_TYPE,
            "model_version": FALLBACK_MODEL_VERSION,
            "next_prediction": value,
            HALF_WIDTH: half_width,
            "uncertainty": {
                "mean": value,
                "std": _finite((model_result.get("uncertainty") or {}).get("std")) or half_width / INTERVAL_Z,
                "lower_95": value - half_width,
                "upper_95": value + half_width,
            },
        }

    @staticmethod
    def _naive_half_width(naive_errors, model_half_width: float | None) -> float | None:
        errors = sorted(naive_errors)

        # split-conformal quantile, as in ConformalWindow.quantile
        rank = math.ceil(INTERVAL_LEVEL * (len(errors) + 1))

        if rank <= len(errors):
            return errors[rank - 1]

        candidates = errors[-1:]

        if model_half_width is not None:
            candidates.append(model_half_width)

        return max(candidates) if candidates else None


def _half_width(uncertainty: dict) -> float | None:
    if uncertainty.get("lower_95") is None or uncertainty.get("upper_95") is None:
        return None

    return (uncertainty["upper_95"] - uncertainty["lower_95"]) / 2


def _finite(value: float | None) -> float | None:
    return value if value is not None and math.isfinite(value) and value >= 0 else None
