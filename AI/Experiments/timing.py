"""Wall-clock helpers shared by the candidates."""

import time

import numpy as np


def median_latency_ms(predict_one, repeats: int = 100, warmup: int = 5) -> float:
    """Median time of one call of `predict_one` (a single-row prediction), in milliseconds."""

    for _ in range(warmup):
        predict_one()

    times = []

    for _ in range(repeats):
        started = time.perf_counter()
        predict_one()
        times.append(time.perf_counter() - started)

    return float(np.median(times) * 1000.0)
