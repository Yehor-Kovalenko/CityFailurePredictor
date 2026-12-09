import numpy as np
import pytest

from AI.Evaluation.injection import (
    AFTERMATH,
    CLEAN,
    DURATIONS,
    INJECTED,
    MAGNITUDES,
    InjectedEvent,
    apply_events,
    cell_cycle,
    plan_events,
)
from AI.Evaluation.scoring import cell_recall, count, metrics


def plan(seed=1, first=24, last=2000, share=0.03, guard=6):
    rng = np.random.default_rng(seed)
    return plan_events(first, last, share, cell_cycle(rng), rng, guard)


def test_plan_is_reproducible_and_changes_with_the_seed():
    assert plan(seed=1) == plan(seed=1)
    assert plan(seed=1) != plan(seed=2)


def test_events_stay_in_the_period_do_not_overlap_and_leave_the_guard_free():
    events = plan()

    assert events[0].start >= 24

    for event, following in zip(events, events[1:]):
        assert following.start >= event.start + event.duration + 6

    assert events[-1].start + events[-1].duration + 6 <= 2000


def test_plan_covers_about_the_requested_share_with_every_kind_of_event():
    events = plan(last=20_000)
    covered = sum(event.duration for event in events)

    assert covered == pytest.approx(0.03 * (20_000 - 24), abs=max(DURATIONS))
    assert {event.factor for event in events} == set(MAGNITUDES)
    assert {event.duration for event in events} == set(DURATIONS)


def test_too_short_period_is_refused():
    with pytest.raises(ValueError, match="too short"):
        plan(last=30, share=0.9)


def test_apply_events_changes_only_the_event_hours_and_labels_the_aftermath():
    values = np.full(12, 10.0)
    events = [InjectedEvent(start=2, duration=2, factor=3.0), InjectedEvent(start=9, duration=1, factor=0.0)]

    changed, labels, event_index = apply_events(values, events, guard=3)

    assert changed.tolist() == [10, 10, 30, 30, 10, 10, 10, 10, 10, 0, 10, 10]
    assert labels.tolist() == [CLEAN] * 2 + [INJECTED] * 2 + [AFTERMATH] * 3 + [CLEAN] * 2 + [INJECTED] + [AFTERMATH] * 2
    assert event_index.tolist() == [-1, -1, 0, 0, -1, -1, -1, -1, -1, 1, -1, -1]
    assert values.tolist() == [10.0] * 12


def verdicts(flagged, judged=None, covered=None):
    flagged = np.array(flagged, dtype=bool)
    n = len(flagged)
    return {
        "judged": np.ones(n, dtype=bool) if judged is None else np.array(judged, dtype=bool),
        "flagged": flagged,
        "bounded": np.ones(n, dtype=bool),
        "covered": np.ones(n, dtype=bool) if covered is None else np.array(covered, dtype=bool),
        "conformal": np.ones(n, dtype=bool),
        "unusual": flagged,
    }


def test_counts_and_metrics_of_a_small_example():
    events = [InjectedEvent(2, 2, 3.0), InjectedEvent(9, 1, 0.0)]
    _, labels, event_index = apply_events(np.full(48, 10.0), events, guard=3)

    flagged = np.zeros(48, dtype=bool)
    flagged[[2, 5, 20]] = True          # one event hour, one aftermath hour, one clean hour
    covered = np.ones(48, dtype=bool)
    covered[[20, 21]] = False

    counts = count(verdicts(flagged, covered=covered), labels, event_index, events, np.ones(48, dtype=bool))
    result = metrics(counts)

    assert (counts["tp"], counts["fn"], counts["fp_clean"], counts["fp_aftermath"]) == (1, 2, 1, 1)
    assert counts["clean_hours"] == 48 - 3 - 6
    assert result["precision"] == pytest.approx(1 / 3)
    assert result["recall"] == pytest.approx(1 / 3)
    assert result["f1"] == pytest.approx(1 / 3)
    assert result["event_recall"] == 0.5
    assert result["false_alarms_per_junction_day"] == pytest.approx(1 / (39 / 24))
    assert result["coverage"] == pytest.approx(37 / 39)
    assert cell_recall(counts, factor=3.0) == (1.0, 1)
    assert cell_recall(counts, duration=1) == (0.0, 1)
    assert cell_recall(counts, factor=3.0, unit="hours") == (0.5, 2)


def test_hours_outside_the_mask_or_without_a_verdict_are_not_counted():
    events = [InjectedEvent(2, 2, 3.0), InjectedEvent(9, 1, 0.0)]
    _, labels, event_index = apply_events(np.full(12, 10.0), events, guard=3)
    flagged = np.ones(12, dtype=bool)
    judged = np.ones(12, dtype=bool)
    judged[:3] = False
    hours = np.arange(12) < 8

    counts = count(verdicts(flagged, judged=judged), labels, event_index, events, hours)

    assert (counts["tp"], counts["fp_clean"], counts["fp_aftermath"]) == (1, 1, 3)
    assert cell_recall(counts) == (1.0, 1)


def test_metrics_without_any_flag_are_defined():
    counts = count(verdicts(np.zeros(6)), np.full(6, CLEAN), np.full(6, -1), [], np.ones(6, dtype=bool))

    assert metrics(counts)["f1"] == 0.0
    assert metrics(counts)["false_alarms_per_junction_day"] == 0.0
