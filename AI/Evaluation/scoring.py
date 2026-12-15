"""Counts and metrics for the anomaly evaluation. Counts add up across junctions and seeds."""

from collections import Counter

import numpy as np

from AI.Evaluation.injection import AFTERMATH, CLEAN, INJECTED


def count(verdicts, labels, event_index, events, hours):
    """
    verdicts: arrays per hour - judged (the reading had a forecast to be compared
    with), flagged, bounded (it had an interval), covered, unusual (p <= alpha),
    conformal (judged by the conformal test). hours: mask of the hours to count.
    """

    judged = verdicts["judged"] & hours
    flagged = verdicts["flagged"] & judged
    clean = judged & (labels == CLEAN)
    injected = judged & (labels == INJECTED)

    counts = Counter({
        "tp": int(np.sum(flagged & injected)),
        "fn": int(np.sum(~flagged & injected)),
        "fp_clean": int(np.sum(flagged & clean)),
        "fp_aftermath": int(np.sum(flagged & judged & (labels == AFTERMATH))),
        "clean_hours": int(np.sum(clean)),
        "bounded": int(np.sum(clean & verdicts["bounded"])),
        "covered": int(np.sum(clean & verdicts["covered"])),
        "conformal": int(np.sum(clean & verdicts["conformal"])),
        "unusual": int(np.sum(clean & verdicts["unusual"])),
    })

    for index, event in enumerate(events):
        event_hours = injected & (event_index == index)

        if not event_hours.any():
            continue

        cell = (event.factor, event.duration)
        counts[("events", *cell)] += 1
        counts[("found", *cell)] += int(flagged[event_hours].any())
        counts[("hours", *cell)] += int(event_hours.sum())
        counts[("hours_found", *cell)] += int(flagged[event_hours].sum())

    return counts


def ratio(numerator, denominator):
    return numerator / denominator if denominator else float("nan")


def metrics(counts):
    false_alarms = counts["fp_clean"] + counts["fp_aftermath"]
    precision = ratio(counts["tp"], counts["tp"] + false_alarms)
    recall = ratio(counts["tp"], counts["tp"] + counts["fn"])
    events = sum(value for key, value in counts.items() if isinstance(key, tuple) and key[0] == "events")
    found = sum(value for key, value in counts.items() if isinstance(key, tuple) and key[0] == "found")

    return {
        "precision": precision,
        "recall": recall,
        "f1": ratio(2 * precision * recall, precision + recall) if precision + recall > 0 else 0.0,
        "event_recall": ratio(found, events),
        "false_alarms_per_junction_day": ratio(counts["fp_clean"], counts["clean_hours"] / 24),
        "aftermath_flags_per_event": ratio(counts["fp_aftermath"], events),
        "coverage": ratio(counts["covered"], counts["bounded"]),
        "unusual_share": ratio(counts["unusual"], counts["conformal"]),
        "conformal_share": ratio(counts["conformal"], counts["clean_hours"]),
    }


def cell_recall(counts, factor=None, duration=None, unit="events"):
    """Recall over the cells that match; unit "events" (any hour found) or "hours". Returns (recall, n)."""

    total, found = ("events", "found") if unit == "events" else ("hours", "hours_found")

    def matches(key, name):
        return (
            isinstance(key, tuple) and key[0] == name
            and factor in (None, key[1]) and duration in (None, key[2])
        )

    n = sum(value for key, value in counts.items() if matches(key, total))
    hit = sum(value for key, value in counts.items() if matches(key, found))

    return ratio(hit, n), n
