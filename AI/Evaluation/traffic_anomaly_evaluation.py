"""
Replays the traffic data set through the real pipeline (real weights, real
detector, a producer that only records) with synthetic anomalies injected at
seeded positions, compares the old z-score rule with the conformal detector
and writes ANOMALY_REPORT.md.

    python -m AI.Evaluation.traffic_anomaly_evaluation --data-path <traffic.csv>

Settings are chosen on March-May 2017 (after a warm-up in January-February);
the reported numbers come from June 2017 only.
"""

import argparse
import logging
import os
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import timezone
from itertools import product
from multiprocessing import get_context
from pathlib import Path

import numpy as np
import pandas as pd

from AI.Domain.Algorithms.traffic_anomaly import (
    CONFORMAL,
    ZSCORE,
    build_traffic_detector,
)
from AI.Domain.Datasets.traffic_dataset import TrafficDataset
from AI.Domain.Datasets.traffic_reading import TrafficReading
from AI.Domain.Models.xgboost_model import XGBoostModel
from AI.Evaluation.injection import (
    DURATIONS,
    MAGNITUDES,
    apply_events,
    cell_cycle,
    plan_events,
)
from AI.Evaluation.report import write_report
from AI.Evaluation.scoring import count, metrics
from AI.Orchestration.request_manager import Request, RequestManager
from AI.Orchestration.traffic_pipeline import TrafficPredictionPipeline

REPLAY_START = pd.Timestamp("2017-01-01")
SELECTION_START = pd.Timestamp("2017-03-01")
TEST_START = pd.Timestamp("2017-06-01")

ALPHAS = (0.002, 0.005, 0.01, 0.02, 0.05)
WINDOWS = (336, 720, 1440)
SCALE_FLOORS = (1, 5, 10, 20)

OLD_RULE = {"method": ZSCORE}

# Hours at the very start of the replay without injections: no forecast exists yet.
LEAD_HOURS = 24

_service = None


class MemoizedXGBoostModel(XGBoostModel):
    """
    The loaded model with a table of predictions. One single-row prediction
    takes ~9 ms and the pipeline asks for three per reading; the table is
    filled with one batch call per seed. A row that is not in the table goes
    to the model, so the table can only make the replay faster.
    """

    def __init__(self, loaded: XGBoostModel):
        self.model = loaded.model
        self.residual_std = loaded.residual_std
        self._known = {}

    def prime(self, X) -> None:
        X = np.asarray(X, dtype=float)
        self._known = {row.tobytes(): prediction for row, prediction in zip(X, self.model.predict(X))}

        sample = X[:: max(1, len(X) // 25)]
        single = np.concatenate([self.model.predict(row.reshape(1, -1)) for row in sample])

        if not np.array_equal(single, self.predict(sample)):
            raise RuntimeError("Batch and single-row predictions of the model differ")

    def predict(self, X):
        X = np.asarray(X, dtype=float)
        known = [self._known.get(row.tobytes()) for row in X]

        if any(prediction is None for prediction in known):
            return self.model.predict(X)

        return np.array(known)


class MemoizedTrafficService:
    """
    The traffic inference service of the application. The forecast after a
    reading does not depend on the detector settings, so within one seed it is
    computed once and reused for every candidate.
    """

    def __init__(self, service):
        self._service = service
        self._forecasts = {}

    def __getattr__(self, name):
        return getattr(self._service, name)

    def start_seed(self, feature_rows) -> None:
        self._forecasts = {}
        self._service.model.prime(feature_rows)

    def predict_next(self, values, last_timestamp, junction_id):
        key = (junction_id, last_timestamp, tuple(values))

        if key not in self._forecasts:
            self._forecasts[key] = self._service.predict_next(values, last_timestamp, junction_id)

        return self._forecasts[key]


class RecordingProducer:
    def __init__(self):
        self.last = None

    def publish(self, key, event):
        self.last = event


def candidate_grid():
    return [
        {"method": CONFORMAL, "alpha": alpha, "window": window, "scale_floor": scale_floor}
        for alpha, window, scale_floor in product(ALPHAS, WINDOWS, SCALE_FLOORS)
        if window >= np.ceil(1 / alpha) - 1
    ]


def load_service():
    """The inference service of the application behind the two memoizing wrappers."""

    global _service

    if _service is None:
        logging.disable(logging.INFO)
        service = RequestManager().traffic_anomaly_service

        if not isinstance(service.model, XGBoostModel):
            raise RuntimeError("The replay is only fast enough for the xgboost traffic model")

        # One thread per worker process; predictions do not depend on it.
        service.model.model.set_params(n_jobs=1)
        service.model = MemoizedXGBoostModel(service.model)
        _service = MemoizedTrafficService(service)

    return _service


def load_readings(data_path):
    df = TrafficDataset(data_path).load()

    return df[df["DateTime"] >= REPLAY_START].sort_values(["DateTime", "Junction"]).reset_index(drop=True)


def build_stream(df, service, seed, share):
    """
    The replayed readings with injected anomalies, in arrival order, and for
    every reading its label. Injections are planned separately before and in
    the test period, so no event crosses the boundary.
    """

    rng = np.random.default_rng(seed)
    cells = cell_cycle(rng)
    guard = service.window_size

    vehicles = df["Vehicles"].to_numpy(dtype=float).copy()
    labels = np.zeros(len(df), dtype=int)
    event_index = np.full(len(df), -1)
    events, feature_rows = [], []

    for junction, group in df.groupby("Junction"):
        rows = group.index.to_numpy()
        test_from = int(np.searchsorted(group["DateTime"].to_numpy(), TEST_START.to_datetime64()))

        planned = (
            plan_events(LEAD_HOURS, test_from, share, cells, rng, guard)
            + plan_events(test_from, len(rows), share, cells, rng, guard)
        )
        changed, junction_labels, junction_events = apply_events(group["Vehicles"], planned, guard)

        vehicles[rows] = changed
        labels[rows] = junction_labels
        event_index[rows] = np.where(junction_events >= 0, junction_events + len(events), -1)
        events.extend(planned)

        X, _ = service.builder.transform(group.assign(Vehicles=changed))
        feature_rows.append(X)

    service.start_seed(np.vstack(feature_rows))

    readings = [
        TrafficReading(
            event_id=f"replay-{row}",
            source="evaluation",
            junction_id=str(junction),
            reading_timestamp=timestamp.to_pydatetime().replace(tzinfo=timezone.utc),
            vehicles=value,
            ingested_at=timestamp.to_pydatetime().replace(tzinfo=timezone.utc),
        )
        for row, (junction, timestamp, value) in enumerate(zip(df["Junction"], df["DateTime"], vehicles))
    ]

    return {
        "readings": readings,
        "labels": labels,
        "event_index": event_index,
        "events": events,
        "time": df["DateTime"].to_numpy(),
        "junction": df["Junction"].to_numpy(),
        "guard": guard,
    }


def replay(service, stream, settings):
    """Runs every reading through a fresh pipeline and returns what was published about it."""

    detector = build_traffic_detector({**service.config.get("anomaly", {}), **settings})
    producer = RecordingProducer()
    pipeline = TrafficPredictionPipeline(service, producer, detector)

    n = len(stream["readings"])
    verdicts = {name: np.zeros(n, dtype=bool) for name in ("judged", "flagged", "bounded", "covered", "conformal", "unusual")}
    error = np.full(n, np.nan)

    for index, reading in enumerate(stream["readings"]):
        producer.last = None
        pipeline.handle(Request(task="traffic", timestamp=reading.reading_timestamp, data=reading))

        observation = producer.last["observation"] if producer.last else None

        if observation is None:
            continue

        verdicts["judged"][index] = True
        verdicts["flagged"][index] = observation["anomaly"]
        verdicts["conformal"][index] = observation["detector"] == CONFORMAL
        verdicts["unusual"][index] = observation["pValue"] is not None and observation["pValue"] <= detector.alpha
        error[index] = observation["vehicles"] - observation["expectedVehicles"]

        if observation["lowerBoundVehicles"] is not None:
            verdicts["bounded"][index] = True
            verdicts["covered"][index] = (
                observation["lowerBoundVehicles"] <= observation["vehicles"] <= observation["upperBoundVehicles"]
            )

    return verdicts, error


def score(stream, verdicts, hours):
    return count(verdicts, stream["labels"], stream["event_index"], stream["events"], hours)


def tune_seed(job):
    """Selection-period counts of every candidate for one seed."""

    data_path, seed, share, candidates = job
    service = load_service()
    stream = build_stream(load_readings(data_path), service, seed, share)

    # Nothing after the selection period is replayed or scored here.
    selection_end = int(np.searchsorted(stream["time"], TEST_START.to_datetime64()))
    stream = {
        name: values if name in ("events", "guard") else values[:selection_end]
        for name, values in stream.items()
    }
    hours = stream["time"] >= SELECTION_START.to_datetime64()

    return [score(stream, replay(service, stream, settings)[0], hours) for settings in candidates]


def report_seed(job):
    """Test-period counts (and month-by-month counts) of the compared rules for one seed."""

    data_path, seed, share, rules = job
    service = load_service()
    stream = build_stream(load_readings(data_path), service, seed, share)

    test = stream["time"] >= TEST_START.to_datetime64()
    months = pd.DatetimeIndex(stream["time"]).month
    result = {}

    for name, settings in rules.items():
        verdicts, error = replay(service, stream, settings)

        result[name] = {
            "test": score(stream, verdicts, test),
            "junctions": {
                int(junction): score(stream, verdicts, test & (stream["junction"] == junction))
                for junction in np.unique(stream["junction"])
            },
            "months": {int(month): score(stream, verdicts, months == month) for month in np.unique(months)},
        }

    clean_test = test & (stream["labels"] == 0) & ~np.isnan(error)
    result["forecast_error"] = {
        int(junction): {
            "mae": float(np.mean(np.abs(error[clean_test & (stream["junction"] == junction)]))),
            "bias": float(np.mean(error[clean_test & (stream["junction"] == junction)])),
            "mean_vehicles": float(np.mean(
                [stream["readings"][i].vehicles for i in np.flatnonzero(clean_test & (stream["junction"] == junction))]
            )),
        }
        for junction in np.unique(stream["junction"])
    }

    return result


def select(candidates, per_seed_counts):
    """
    The candidate with the highest hour-level F1 in the selection period
    (mean over seeds); ties go to the one with fewer false alarms.
    """

    table = []

    for index, settings in enumerate(candidates):
        seeds = [metrics(counts[index]) for counts in per_seed_counts]
        pooled = metrics(sum((counts[index] for counts in per_seed_counts), Counter()))

        table.append({
            "settings": settings,
            "f1": float(np.mean([seed["f1"] for seed in seeds])),
            "f1_std": float(np.std([seed["f1"] for seed in seeds])),
            "pooled": pooled,
        })

    table.sort(key=lambda row: (-round(row["f1"], 4), row["pooled"]["false_alarms_per_junction_day"]))

    return table


def run(data_path, output, seeds, tuning_seeds, share, workers):
    candidates = candidate_grid()

    with ProcessPoolExecutor(max_workers=workers, mp_context=get_context("spawn")) as pool:
        tuned = list(pool.map(tune_seed, [(data_path, seed, share, candidates) for seed in tuning_seeds]))
        selection = select(candidates, tuned)
        chosen = selection[0]["settings"]

        rules = {
            "zscore": OLD_RULE,
            "conformal": chosen,
            # the same detector when every flagged score is left out of the window
            "conformal_uncapped": {**chosen, "max_excluded_share": 1.0},
        }
        reported = list(pool.map(report_seed, [(data_path, seed, share, rules) for seed in seeds]))

    shipped = load_service().config.get("anomaly", {})

    write_report(
        output,
        seeds=seeds,
        tuning_seeds=tuning_seeds,
        share=share,
        selection=selection,
        chosen=chosen,
        reported=reported,
        shipped=shipped,
        magnitudes=MAGNITUDES,
        durations=DURATIONS,
        guard=load_service().window_size,
    )

    return chosen


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-path", default=os.environ.get("CFP_TRAFFIC_CSV"), help="traffic.csv (env: CFP_TRAFFIC_CSV)")
    parser.add_argument("--output", default=str(Path(__file__).with_name("ANOMALY_REPORT.md")))
    parser.add_argument("--seeds", type=int, default=20, help="number of injection seeds (0 .. n-1)")
    parser.add_argument("--tuning-seeds", type=int, default=10, help="how many of them the settings are chosen on")
    parser.add_argument("--share", type=float, default=0.02, help="share of hours with an injected anomaly")
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args(argv)

    if not args.data_path:
        parser.error("--data-path or CFP_TRAFFIC_CSV is required")

    seeds = list(range(args.seeds))
    chosen = run(args.data_path, args.output, seeds, seeds[:args.tuning_seeds], args.share, args.workers)

    print(f"Chosen settings: {chosen}")
    print(f"Report written to {args.output}")


if __name__ == "__main__":
    main()
