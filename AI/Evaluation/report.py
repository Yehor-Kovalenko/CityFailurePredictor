"""Writes ANOMALY_REPORT.md from the counts of the traffic anomaly evaluation."""

from collections import Counter

import numpy as np

from AI.Evaluation.scoring import cell_recall, metrics

MONTHS = {1: "January", 2: "February", 3: "March", 4: "April", 5: "May", 6: "June"}
RULES = {
    "zscore": "old z-score rule",
    "conformal": "conformal",
    "conformal_uncapped": "conformal, no share cap",
}


def pooled(reported, rule, *path):
    total = Counter()

    for seed in reported:
        counts = seed[rule]
        for key in path:
            counts = counts[key]
        total.update(counts)

    return total


def spread(reported, rule, name):
    values = [metrics(seed[rule]["test"])[name] for seed in reported]

    return f"{np.nanmean(values):.3f} ± {np.nanstd(values):.3f}"


def paired_difference(reported, name):
    """Conformal minus old rule, seed by seed (both saw the same injections)."""

    differences = np.array([
        metrics(seed["conformal"]["test"])[name] - metrics(seed["zscore"]["test"])[name] for seed in reported
    ])
    mean, std = float(np.mean(differences)), float(np.std(differences))

    if abs(mean) <= std:
        verdict = "no difference that stands out from the variation between seeds"
    else:
        verdict = "higher with the conformal detector" if mean > 0 else "lower with the conformal detector"

    return [f"{mean:+.3f} ± {std:.3f}", f"{int(np.sum(differences > 0))} / {int(np.sum(differences < 0))}", verdict]


def pooled_month_rate(reported, month):
    return metrics(pooled(reported, "conformal_uncapped", "months", month))["false_alarms_per_junction_day"]


def table(header, rows):
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join(" --- " for _ in header) + "|"]
    lines += ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]

    return "\n".join(lines)


def label(factor):
    return "→ 0" if factor == 0 else f"×{factor:g}"


def settings_text(settings):
    return f"alpha = {settings['alpha']}, window = {settings['window']}, scale_floor = {settings['scale_floor']}"


def recall_table(reported, magnitudes, durations, unit):
    old, new = pooled(reported, "zscore", "test"), pooled(reported, "conformal", "test")
    rows = []

    for factor in magnitudes:
        row = [label(factor)]

        for duration in (*durations, None):
            old_recall, n = cell_recall(old, factor, duration, unit)
            new_recall, _ = cell_recall(new, factor, duration, unit)
            row.append(f"{old_recall:.2f} → {new_recall:.2f} (n={n})")

        rows.append(row)

    row = ["all"]

    for duration in (*durations, None):
        old_recall, n = cell_recall(old, None, duration, unit)
        new_recall, _ = cell_recall(new, None, duration, unit)
        row.append(f"{old_recall:.2f} → {new_recall:.2f} (n={n})")

    rows.append(row)

    return table(["Magnitude", *[f"{duration} h" for duration in durations], "all durations"], rows)


def write_report(output, seeds, tuning_seeds, share, selection, chosen, reported, shipped, magnitudes, durations, guard):
    alpha = chosen["alpha"]
    test = {rule: metrics(pooled(reported, rule, "test")) for rule in RULES}
    junctions = sorted(reported[0]["zscore"]["junctions"])
    shipped_matches = all(shipped.get(name) == value for name, value in chosen.items())

    headline = table(
        ["Rule", "Precision", "Recall (hours)", "F1", "Event recall", "False alarms / junction / day",
         f"Flags in the {guard} h after an event, per event", "95 % interval coverage"],
        [
            [
                RULES[rule],
                f"{test[rule]['precision']:.3f}",
                f"{test[rule]['recall']:.3f}",
                f"{test[rule]['f1']:.3f} ({spread(reported, rule, 'f1')})",
                f"{test[rule]['event_recall']:.3f} ({spread(reported, rule, 'event_recall')})",
                (
                    f"{test[rule]['false_alarms_per_junction_day']:.3f} "
                    f"({spread(reported, rule, 'false_alarms_per_junction_day')})"
                ),
                f"{test[rule]['aftermath_flags_per_event']:.3f}",
                f"{test[rule]['coverage']:.3f}",
            ]
            for rule in RULES
        ],
    )

    junction_rows = []

    for junction in junctions:
        old = metrics(pooled(reported, "zscore", "junctions", junction))
        new = metrics(pooled(reported, "conformal", "junctions", junction))
        error = {
            name: np.mean([seed["forecast_error"][junction][name] for seed in reported])
            for name in ("mean_vehicles", "mae", "bias")
        }

        junction_rows.append([
            junction,
            f"{error['mean_vehicles']:.1f}",
            f"{error['mae']:.2f}",
            f"{error['bias']:+.2f}",
            f"{old['false_alarms_per_junction_day']:.3f} → {new['false_alarms_per_junction_day']:.3f}",
            f"{old['event_recall']:.2f} → {new['event_recall']:.2f}",
            f"{old['coverage']:.3f} → {new['coverage']:.3f}",
            f"{new['unusual_share']:.4f}",
        ])

    month_rows = []

    for month, name in MONTHS.items():
        by_rule = {rule: metrics(pooled(reported, rule, "months", month)) for rule in RULES}

        month_rows.append([
            name,
            f"{by_rule['zscore']['false_alarms_per_junction_day']:.3f}",
            f"{by_rule['conformal']['false_alarms_per_junction_day']:.3f}",
            f"{by_rule['conformal_uncapped']['false_alarms_per_junction_day']:.3f}",
            f"{by_rule['conformal']['unusual_share']:.4f}",
            f"{by_rule['conformal_uncapped']['unusual_share']:.4f}",
            f"{by_rule['conformal']['coverage']:.3f}",
            f"{by_rule['conformal_uncapped']['coverage']:.3f}",
        ])

    grid_rows = [
        [
            rank + 1,
            row["settings"]["alpha"],
            row["settings"]["window"],
            row["settings"]["scale_floor"],
            f"{row['f1']:.3f} ± {row['f1_std']:.3f}",
            f"{row['pooled']['event_recall']:.3f}",
            f"{row['pooled']['false_alarms_per_junction_day']:.3f}",
            f"{row['pooled']['coverage']:.3f}",
        ]
        for rank, row in enumerate(selection[:10])
    ]

    best_by_alpha = []

    for value in sorted({row["settings"]["alpha"] for row in selection}):
        row = next(row for row in selection if row["settings"]["alpha"] == value)
        best_by_alpha.append([
            value,
            row["settings"]["window"],
            row["settings"]["scale_floor"],
            f"{row['f1']:.3f} ± {row['f1_std']:.3f}",
            f"{row['pooled']['event_recall']:.3f}",
            f"{row['pooled']['false_alarms_per_junction_day']:.3f}",
            f"{24 * value:.2f} … {48 * value:.2f}",
        ])

    junction_recalls = ", ".join(
        f"junction {junction}: "
        f"{metrics(pooled(reported, 'zscore', 'junctions', junction))['event_recall']:.2f} → "
        f"{metrics(pooled(reported, 'conformal', 'junctions', junction))['event_recall']:.2f}"
        for junction in junctions
    )

    magnitude_recalls = ", ".join(
        f"{label(factor)}: "
        f"{cell_recall(pooled(reported, 'zscore', 'test'), factor)[0]:.2f} → "
        f"{cell_recall(pooled(reported, 'conformal', 'test'), factor)[0]:.2f}"
        for factor in magnitudes
    )

    events_in_test = sum(
        value for key, value in pooled(reported, "zscore", "test").items()
        if isinstance(key, tuple) and key[0] == "events"
    )

    text = f"""# Traffic anomaly detection: evaluation on injected anomalies

Generated by `AI/Evaluation/traffic_anomaly_evaluation.py`; do not edit by hand.

```bash
python -m AI.Evaluation.traffic_anomaly_evaluation --data-path <path to traffic.csv> --seeds {len(seeds)} --tuning-seeds {len(tuning_seeds)} --share {share}
```

## Summary (June 2017, {len(seeds)} seeds)

- Finding injected anomalies: F1 {test["zscore"]["f1"]:.3f} (old rule) and {test["conformal"]["f1"]:.3f} (conformal), event recall
  {test["zscore"]["event_recall"]:.3f} and {test["conformal"]["event_recall"]:.3f}. Seed by seed: F1 - {paired_difference(reported, "f1")[2]};
  event recall - {paired_difference(reported, "event_recall")[2]}.
- The pooled numbers hide a trade: by magnitude the event recall goes {magnitude_recalls};
  per junction it goes {junction_recalls}.
- False alarms on untouched hours: {test["zscore"]["false_alarms_per_junction_day"]:.3f} (old rule) and
  {test["conformal"]["false_alarms_per_junction_day"]:.3f} (conformal) per junction and day: {paired_difference(reported, "false_alarms_per_junction_day")[2]}.
- The published 95 % interval covers {test["zscore"]["coverage"]:.1%} of the untouched readings with the constant standard
  deviation and {test["conformal"]["coverage"]:.1%} with the conformal quantile.
- Leaving out every flagged score without the share cap: {test["conformal_uncapped"]["false_alarms_per_junction_day"]:.3f} false
  alarms per junction and day in June, after {pooled_month_rate(reported, 1):.3f} in January.
- All of this is one month of one data set with synthetic anomalies; see Protocol and Limits.

## Protocol

- The data set has no anomaly labels. The hourly readings of 2017-01-01 … 2017-06-30 (4 junctions) are replayed
  in arrival order through `TrafficPredictionPipeline` with the shipped model weights, the real detector and a
  producer that only records the events. Everything below is read from the published events.
- Synthetic anomalies are injected into the readings before the replay: the measured volume is multiplied by
  {", ".join(label(factor) for factor in magnitudes)} for {", ".join(str(d) for d in durations)} hours, at seeded random
  positions, about {share:.0%} of the hours of every junction. The model sees the injected values in its input,
  as it would see a real jam.
- {len(seeds)} seeds (0 … {len(seeds) - 1}). Both rules see exactly the same readings for a seed.
- **Tuning uses March-May 2017 only** (January-February is warm-up for every candidate), on the first
  {len(tuning_seeds)} seeds; the tuning replays stop on May 31. The model itself was trained on data before 2017
  and its standard deviation was fitted on January-May.
- **All reported numbers come from June 2017 only. That is one month: {events_in_test} injected events over all
  seeds and junctions, 720 hours per junction, the same 720 real hours in every seed.** Seeds vary the
  injections, not the traffic, so the ± (standard deviation over seeds) understates the real uncertainty.
- An injected event counts as found when any of its hours is flagged. Hour-level precision counts every flag
  on a non-injected hour as false, including the {guard} hours after an event during which the forecast is still
  built from injected values ("aftermath"). False alarms per junction and day are counted on the remaining,
  untouched hours.
- **Real anomalies in the data are not labelled and count as false alarms for both rules.** The false-alarm
  numbers are therefore upper bounds.
- ×1.25 and ×0.75 are below `min_relative_deviation` = 0.5: neither rule is meant to find them. They are in
  every table and in every average.

## Choice of the defaults

Grid: alpha ∈ {{{", ".join(str(a) for a in sorted({r["settings"]["alpha"] for r in selection}))}}},
window ∈ {{{", ".join(str(w) for w in sorted({r["settings"]["window"] for r in selection}))}}} hours,
scale_floor ∈ {{{", ".join(str(c) for c in sorted({r["settings"]["scale_floor"] for r in selection}))}}} vehicles;
{len(selection)} valid combinations (the window must hold at least ceil(1/alpha) − 1 scores).
Criterion, fixed before looking at June: highest hour-level F1 on March-May, mean over the tuning seeds;
ties go to fewer false alarms.

**Chosen: {settings_text(chosen)}.**
{"The shipped `inference_config.json` uses these values." if shipped_matches else "**The shipped `inference_config.json` differs from this choice.**"}

Best candidate for every alpha (March-May):

{table(["alpha", "window", "scale_floor", "F1 (mean ± std over seeds)", "Event recall", "False alarms / junction / day", "Readings with p ≤ alpha per junction and day without anomalies: about … at most"], best_by_alpha)}

Top 10 of the grid (March-May):

{table(["#", "alpha", "window", "scale_floor", "F1 (mean ± std over seeds)", "Event recall", "False alarms / junction / day", "Interval coverage"], grid_rows)}

Expected false alarms for the chosen alpha: without anomalies about 24·alpha = {24 * alpha:.2f} readings per junction
and day have p ≤ alpha, and at most about 24·(alpha + max_excluded_share) = {48 * alpha:.2f} when the full share of
scores is being left out; only those that are also at least 50 % away from the forecast become alarms.
Measured in June on untouched hours:
{test["conformal"]["unusual_share"]:.4f} of the readings had p ≤ alpha ({24 * test["conformal"]["unusual_share"]:.2f} per junction
and day) and {test["conformal"]["false_alarms_per_junction_day"]:.3f} per junction and day were alarms.

## Results on June 2017

Pooled over seeds and junctions; in brackets mean ± standard deviation over seeds.

{headline}

Difference conformal − old rule, seed by seed (both rules see the same injections in a seed):

{table(["Metric", "Mean ± std of the difference", "Seeds higher / lower", "Reading"], [
        ["F1 (hours)", *paired_difference(reported, "f1")],
        ["Event recall", *paired_difference(reported, "event_recall")],
        ["False alarms / junction / day", *paired_difference(reported, "false_alarms_per_junction_day")],
        ["95 % interval coverage", *paired_difference(reported, "coverage")],
    ])}

The seeds change the injected anomalies, not the traffic of June: every seed counts false alarms on nearly
the same real hours. A difference in false alarms or coverage that is stable over seeds is therefore still
a statement about one month.

Event-level recall, old rule → conformal (n = injected events):

{recall_table(reported, magnitudes, durations, "events")}

Hour-level recall, old rule → conformal (n = injected hours):

{recall_table(reported, magnitudes, durations, "hours")}

Per junction (old rule → conformal). Forecast error is measured on untouched June hours; bias = measured − forecast:

{table(["Junction", "Mean vehicles / h", "Forecast MAE", "Forecast bias", "False alarms / day", "Event recall", "95 % interval coverage", "Share of readings with p ≤ alpha"], junction_rows)}

## Why the share of left-out scores is capped

Leaving every flagged score out of the calibration window cuts its top again and again: the threshold sinks
and more and more ordinary readings get p ≤ alpha. The table follows the replay month by month (untouched
hours; January-May are the months the settings were tuned on and are shown for the trend only).

{table(["Month", "False alarms / junction / day: old rule", "conformal", "conformal, no share cap", "Share with p ≤ alpha: conformal", "conformal, no share cap", "Interval coverage: conformal", "conformal, no share cap"], month_rows)}

## Limits

- One test month, one city, four junctions, synthetic anomalies with a rectangular shape. Real incidents build
  up and fade; nothing here measures how well either rule finds them.
- The forecast is poor on some junctions in 2017 (see the per-junction table: junction 1 is under-forecast,
  junction 4 has no data before 2017 and was not in the training period). The detector judges deviations
  from that forecast, so a biased forecast costs recall for drops and precision for surges. The conformal
  interval is wide where the forecast is poor; that is what makes it cover.
- Hourly forecast errors are autocorrelated and their size changes with the hour of the day, so the scores are
  not exchangeable and the p-values are approximate. The measured share of readings with p ≤ alpha is the
  number to trust, not the nominal alpha.
- The injected share ({share:.0%} of the hours) is an assumption. When anomalous hours are more frequent than the
  share cap, the surplus scores enter the calibration window and the detector becomes less sensitive.
- The detector state is in memory. After a restart a junction uses the old rule for ceil(1/alpha) − 1 readings.
"""

    with open(output, "w", encoding="utf-8") as file:
        file.write(text)
