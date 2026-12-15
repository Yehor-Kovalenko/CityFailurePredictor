"""Synthetic traffic anomalies for the evaluation: where they go and how hours are labelled."""

from dataclasses import dataclass
from itertools import cycle, product

import numpy as np

CLEAN, INJECTED, AFTERMATH = 0, 1, 2

# Factors applied to the measured volume. x1.25 and x0.75 are below the
# detector's min_relative_deviation of 0.5: neither rule is meant to find
# them, and they are found only where the forecast is off in the same direction.
MAGNITUDES = (1.25, 1.5, 2.0, 3.0, 0.75, 0.5, 0.25, 0.0)
DURATIONS = (1, 3, 6)


@dataclass(frozen=True)
class InjectedEvent:
    start: int
    duration: int
    factor: float


def cell_cycle(rng):
    """Every (factor, duration) pair in a seeded random order, again and again."""

    cells = list(product(MAGNITUDES, DURATIONS))

    return cycle([cells[i] for i in rng.permutation(len(cells))])


def plan_events(first_hour, last_hour, share, cells, rng, guard):
    """
    Events in hours [first_hour, last_hour) that cover about `share` of them.
    Events do not overlap and each is followed by at least `guard` untouched
    hours, during which the model still sees injected values in its input.
    """

    chosen, covered = [], 0

    while covered < share * (last_hour - first_hour):
        factor, duration = next(cells)
        chosen.append((factor, duration))
        covered += duration

    free = (last_hour - first_hour) - sum(duration + guard for _, duration in chosen)

    if free < 0:
        raise ValueError("The period is too short for this share of injected hours")

    gaps = np.diff(np.sort(rng.integers(0, free + 1, size=len(chosen))), prepend=0)

    events, position = [], first_hour

    for (factor, duration), gap in zip(chosen, gaps):
        position += int(gap)
        events.append(InjectedEvent(position, duration, factor))
        position += duration + guard

    return events


def apply_events(values, events, guard):
    """Returns the changed series, the label of every hour and the index of its event (-1: none)."""

    changed = np.asarray(values, dtype=float).copy()
    labels = np.full(len(changed), CLEAN)
    event_index = np.full(len(changed), -1)

    for index, event in enumerate(events):
        hours = slice(event.start, event.start + event.duration)
        after = slice(hours.stop, hours.stop + guard)

        changed[hours] = np.round(changed[hours] * event.factor)
        labels[hours] = INJECTED
        labels[after] = AFTERMATH
        event_index[hours] = index

    return changed, labels, event_index
