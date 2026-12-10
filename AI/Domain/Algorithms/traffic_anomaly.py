import math
from collections import deque
from dataclasses import dataclass

from AI.Domain.Algorithms.conformal import ConformalWindow

SURGE = "SURGE"
DROP = "DROP"

CONFORMAL = "conformal"
ZSCORE = "zscore"

INTERVAL_LEVEL = 0.95


@dataclass(frozen=True)
class ObservationAssessment:
    anomaly_type: str | None
    # Signed distance from the forecast in forecast standard deviations.
    score: float
    p_value: float | None = None
    detector: str = ZSCORE
    # |observed - expected| / scale; what commit() adds to the calibration window.
    nonconformity: float | None = None

    @property
    def is_anomaly(self) -> bool:
        return self.anomaly_type is not None


class _JunctionState:
    def __init__(self, window: int):
        self.window = ConformalWindow(window)
        self.flagged_in_a_row = 0
        self.last_timestamp = None
        self.readings = 0
        # positions (in `readings`) of the scores that were left out of the window
        self.left_out = deque()


def _require_open_unit_interval(name, value):
    if math.isnan(value) or value <= 0 or value >= 1:
        raise ValueError(f"{name} must be between 0 and 1, got {value}")


class TrafficAnomalyDetector:
    """
    Two signals, both per junction:

    - anomaly: the measured number of vehicles is far from what the model
      expected for that hour. Far above is a SURGE (an unexpected jam), far
      below is a DROP (traffic that stopped arriving, e.g. a closed road).
    - congestion: the forecast for the next hour reaches the volume at which
      the junction is considered congested (`congestion_thresholds`).

    "Far" is decided by an online conformal test. The non-conformity score of
    a reading is |observed - expected| / max(expected, scale_floor), so a busy
    and a quiet junction are measured on the same relative scale. The score is
    compared with the last `window` scores of the same junction:
    p = (1 + #{s_i >= s}) / (n + 1), and the reading is an anomaly when
    p <= alpha and it is at least `min_relative_deviation` of the expected
    value away. Without real anomalies about 24 * alpha readings per junction
    and day have p <= alpha (up to 24 * (alpha + max_excluded_share), see
    below); the relative-deviation condition removes those of them that are
    too small to matter.

    Until a junction has `min_calibration` scores the old rule is used: at
    least `z_threshold` forecast standard deviations (one constant stored with
    the weights) and `min_relative_deviation` away.

    assess() never changes state. commit() must be called once the event for
    the reading was published; it ignores a timestamp it has already seen.

    The score of a flagged reading is left out of the window, so that one jam
    does not hide the next one. Two caps keep that from going wrong:

    - after `max_consecutive_excluded` flagged readings in a row the scores are
      added again, so a lasting change of level is absorbed and the alarms stop;
    - at most the share `max_excluded_share` (default: alpha) of the last
      `window` readings is left out. Without this cap the top `alpha` of the
      window is cut off again and again, the threshold sinks and the alarms
      multiply. With it the share of readings with p <= alpha settles at about
      alpha + max_excluded_share instead.
    """

    def __init__(
            self,
            z_threshold=3.0,
            min_relative_deviation=0.5,
            congestion_thresholds=None,
            method=CONFORMAL,
            alpha=0.01,
            window=720,
            min_calibration=None,
            scale_floor=5.0,
            max_consecutive_excluded=6,
            max_excluded_share=None,
    ):
        if method not in (CONFORMAL, ZSCORE):
            raise ValueError(f"Unknown anomaly method: {method!r}")

        _require_open_unit_interval("alpha", alpha)

        # With fewer scores the smallest possible p-value, 1 / (n + 1), is above alpha.
        smallest_useful = math.ceil(1 / alpha) - 1

        if min_calibration is None:
            min_calibration = smallest_useful
        elif min_calibration < smallest_useful:
            raise ValueError(
                f"min_calibration={min_calibration} can never reach alpha={alpha}; "
                f"it must be at least {smallest_useful}"
            )

        if window < min_calibration:
            raise ValueError(f"window={window} is smaller than min_calibration={min_calibration}")

        if scale_floor <= 0:
            raise ValueError(f"scale_floor must be positive, got {scale_floor}")

        self.z_threshold = z_threshold
        self.min_relative_deviation = min_relative_deviation
        self.congestion_thresholds = {
            str(junction): float(threshold)
            for junction, threshold in (congestion_thresholds or {}).items()
        }

        self.method = method
        self.alpha = alpha
        self.window = int(window)
        self.min_calibration = int(min_calibration)
        self.scale_floor = float(scale_floor)
        self.max_consecutive_excluded = int(max_consecutive_excluded)
        self.max_excluded_share = alpha if max_excluded_share is None else float(max_excluded_share)
        self.max_excluded = int(self.max_excluded_share * self.window)

        self._junctions: dict[str, _JunctionState] = {}

    # ----------------------------
    # anomaly
    # ----------------------------
    def assess_observation(self, observed, expected, std) -> ObservationAssessment:
        """The cold-start rule: forecast standard deviations and relative deviation."""

        score = self._z_score(observed, expected, std)

        return ObservationAssessment(
            self._direction(observed, expected, abs(score) >= self.z_threshold),
            score,
            nonconformity=self._nonconformity(observed, expected),
        )

    def assess(self, junction_id, observed, expected, std=None) -> ObservationAssessment:
        if not self.is_warm(junction_id):
            return self.assess_observation(observed, expected, std)

        nonconformity = self._nonconformity(observed, expected)
        p_value = self._junctions[str(junction_id)].window.p_value(nonconformity)

        return ObservationAssessment(
            self._direction(observed, expected, p_value <= self.alpha),
            self._z_score(observed, expected, std),
            p_value=p_value,
            detector=CONFORMAL,
            nonconformity=nonconformity,
        )

    def commit(self, junction_id, timestamp, assessment: ObservationAssessment) -> None:
        state = self._junctions.setdefault(str(junction_id), _JunctionState(self.window))

        if state.last_timestamp is not None and timestamp <= state.last_timestamp:
            return

        state.last_timestamp = timestamp
        state.readings += 1

        while state.left_out and state.left_out[0] <= state.readings - self.window:
            state.left_out.popleft()

        if not assessment.is_anomaly:
            state.flagged_in_a_row = 0
        else:
            state.flagged_in_a_row += 1

            if (
                state.flagged_in_a_row <= self.max_consecutive_excluded
                and len(state.left_out) < self.max_excluded
            ):
                state.left_out.append(state.readings)
                return

        state.window.add(assessment.nonconformity)

    def empty_copy(self) -> "TrafficAnomalyDetector":
        """A detector with the same settings and no calibration scores."""

        return type(self)(**{name: getattr(self, name) for name in DETECTOR_SETTINGS})

    def is_warm(self, junction_id) -> bool:
        state = self._junctions.get(str(junction_id))

        return self.method == CONFORMAL and state is not None and len(state.window) >= self.min_calibration

    def calibration(self, junction_id) -> ConformalWindow | None:
        state = self._junctions.get(str(junction_id))

        return state.window if state else None

    def interval(self, junction_id, expected) -> tuple[float, float] | None:
        """
        95 % interval around a forecast from the calibration scores; None until
        warm. The scores that were left out count as larger than all others, so
        the interval is meant to cover 95 % of all readings, flagged or not.
        They are counted over the last `window` readings, a slightly shorter
        time than the window of kept scores spans, which errs on the wide side.
        """

        if not self.is_warm(junction_id):
            return None

        state = self._junctions[str(junction_id)]
        quantile = state.window.quantile(INTERVAL_LEVEL, left_out=len(state.left_out))

        if quantile is None:
            return None

        half_width = quantile * max(expected, self.scale_floor)

        return max(0.0, expected - half_width), expected + half_width

    def _nonconformity(self, observed, expected) -> float:
        return abs(observed - expected) / max(expected, self.scale_floor)

    def _direction(self, observed, expected, unusual) -> str | None:
        far_enough = abs(observed - expected) >= self.min_relative_deviation * max(expected, 1.0)

        if not (unusual and far_enough):
            return None

        return SURGE if observed > expected else DROP

    @staticmethod
    def _z_score(observed, expected, std) -> float:
        return (observed - expected) / std if std and std > 0 else 0.0

    # ----------------------------
    # congestion
    # ----------------------------
    def congestion_threshold(self, junction_id) -> float | None:
        return self.congestion_thresholds.get(str(junction_id))

    def congestion_expected(self, junction_id, predicted_vehicles) -> bool:
        threshold = self.congestion_threshold(junction_id)

        return threshold is not None and predicted_vehicles >= threshold


DETECTOR_SETTINGS = (
    "z_threshold",
    "min_relative_deviation",
    "congestion_thresholds",
    "method",
    "alpha",
    "window",
    "min_calibration",
    "scale_floor",
    "max_consecutive_excluded",
    "max_excluded_share",
)


def build_traffic_detector(anomaly_config: dict | None) -> TrafficAnomalyDetector:
    """Builds the detector from the "anomaly" section of the traffic inference config."""

    anomaly_config = anomaly_config or {}

    return TrafficAnomalyDetector(**{
        name: anomaly_config[name] for name in DETECTOR_SETTINGS if name in anomaly_config
    })
