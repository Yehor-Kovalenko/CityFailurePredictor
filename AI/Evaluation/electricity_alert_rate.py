"""
How many alerts per household and day do the absolute and the relative
electricity rule of the decision service raise? Replays half-hourly readings
offline with the application's TypicalProfile as the typical value and two
predictions - "the next half hour equals this one" (persistence) and the
shipped model - and writes ELECTRICITY_ALERT_REPORT.md.

    python -m AI.Evaluation.electricity_alert_rate --data-path datasets/sample/LCL-June2015v2_0.csv
"""

import argparse
import logging
from itertools import product
from pathlib import Path

import numpy as np
import pandas as pd

from AI.Domain.Algorithms.typical_profile import TypicalProfile
from AI.Evaluation.report import table
from AI.Orchestration.request_manager import RequestManager

KWH_COLUMN = "KWH/hh (per half hour)"
STEP = pd.Timedelta(minutes=30)

# Absolute thresholds of the decision service (app.decision.thresholds.*).
ABSOLUTE_HIGH_KWH = 1.8

# The defaults of app.decision.relative.* in the decision service, and what they were before this measurement.
DEFAULTS = {"high_ratio": 2.0, "floor_kwh": 1.5, "cooldown_hours": 6.0, "min_samples": 7}
FIRST_PROPOSAL = {**DEFAULTS, "floor_kwh": 0.5}
# Looser than the defaults: about one alert of the relative rule per household and week.
WEEKLY_ALTERNATIVE = {**DEFAULTS, "floor_kwh": 1.0, "cooldown_hours": 24.0}

HIGH_RATIOS = (2.0, 3.0, 4.0)
FLOORS_KWH = (0.5, 1.0, 1.2, 1.5)
COOLDOWNS_HOURS = (0.0, 6.0, 12.0, 24.0)


def load_readings(data_path) -> pd.DataFrame:
    df = pd.read_csv(data_path, skipinitialspace=True, na_values=["Null"])
    df.columns = [column.strip() for column in df.columns]
    df = df.rename(columns={"LCLid": "household", "DateTime": "time", KWH_COLUMN: "kwh"})
    df["time"] = pd.to_datetime(df["time"])

    return (
        df.dropna(subset=["kwh"])
        .drop_duplicates(subset=["household", "time"])
        .sort_values(["household", "time"])
        .reset_index(drop=True)[["household", "time", "kwh"]]
    )


def persistence_forecast(readings: pd.DataFrame) -> pd.DataFrame:
    """The next half hour equals this one; no interval."""

    return pd.DataFrame({"predicted": readings["kwh"], "upper": readings["kwh"]})


def model_forecast(readings: pd.DataFrame, energy_service) -> pd.DataFrame:
    """
    The shipped model's forecast for the next half hour and the upper end of
    its 95 % interval, wherever the readings before are an unbroken run as long
    as the model's input; NaN elsewhere.
    """

    window = energy_service.window_size
    kwh = readings["kwh"].to_numpy()
    time = readings["time"].to_numpy()
    household = readings["household"].to_numpy()

    last = np.arange(window - 1, len(readings))
    unbroken = (
        (household[last] == household[last - window + 1])
        & (time[last] - time[last - window + 1] == (window - 1) * STEP.to_timedelta64())
    )
    X = np.lib.stride_tricks.sliding_window_view(kwh, window)[unbroken]

    predicted = np.full(len(readings), np.nan)
    upper = np.full(len(readings), np.nan)
    predicted[last[unbroken]] = np.maximum(0.0, energy_service.model.predict(X))
    upper[last[unbroken]] = np.maximum(0.0, energy_service.model.predict_interval(X, confidence=0.95)[1])

    return pd.DataFrame({"predicted": predicted, "upper": upper})


def predictions_with_typical(readings: pd.DataFrame, forecast: pd.DataFrame, smoothing: float) -> pd.DataFrame:
    """
    One row per forecast: the predicted half hour, the forecast and the typical
    value of that half hour as the AI service would publish it (from the
    readings up to the one before the forecast was made).
    """

    profile = TypicalProfile(smoothing=smoothing)
    typical, samples = [], []

    for household, time, kwh in zip(readings["household"], readings["time"], readings["kwh"]):
        value, count = profile.typical(household, time + STEP)
        typical.append(np.nan if value is None else value)
        samples.append(count)
        profile.update(household, time, kwh)

    predictions = pd.DataFrame({
        "household": readings["household"],
        "target": readings["time"] + STEP,
        "predicted": forecast["predicted"].to_numpy(),
        "upper": forecast["upper"].to_numpy(),
        "typical": typical,
        "samples": samples,
    })

    return predictions.dropna(subset=["predicted"]).reset_index(drop=True)


def absolute_alerts(predictions: pd.DataFrame) -> np.ndarray:
    """
    The decision service rates a prediction HIGH or CRITICAL when the forecast
    or the upper end of its interval reaches the high threshold (its score
    never gets there earlier).
    """

    return (predictions[["predicted", "upper"]].max(axis=1) >= ABSOLUTE_HIGH_KWH).to_numpy()


def relative_flags(predictions: pd.DataFrame, high_ratio, floor_kwh, min_samples) -> np.ndarray:
    """The predictions the relative rule rates HIGH or CRITICAL."""

    typical = predictions["typical"].to_numpy()

    return (
        (predictions["samples"].to_numpy() >= min_samples)
        & (typical > 0)
        & (predictions["predicted"].to_numpy() >= floor_kwh)
        & (predictions["predicted"].to_numpy() >= high_ratio * np.where(typical > 0, typical, np.inf))
    )


def apply_cooldown(predictions: pd.DataFrame, candidates: np.ndarray, cooldown_hours: float) -> np.ndarray:
    """Of the candidate alerts, those that are not within the cooldown of the previous alert of their household."""

    alerts = np.zeros(len(predictions), dtype=bool)
    cooldown = pd.Timedelta(hours=cooldown_hours)
    last = {}

    households = predictions["household"].to_numpy()
    targets = predictions["target"].to_numpy()

    for index in np.flatnonzero(candidates):
        household, target = households[index], targets[index]

        if household not in last or target - last[household] >= cooldown:
            alerts[index] = True
            last[household] = target

    return alerts


def household_days(predictions: pd.DataFrame) -> pd.Series:
    return predictions.groupby("household")["target"].agg(lambda t: (t.max() - t.min()) / pd.Timedelta(days=1))


def alert_rates(predictions: pd.DataFrame, high_ratio, floor_kwh, cooldown_hours, min_samples) -> dict:
    """Alerts per household and day, per household, for each way of combining the rules."""

    absolute = absolute_alerts(predictions)
    flagged = relative_flags(predictions, high_ratio, floor_kwh, min_samples)
    # What the decision service does: the cooldown applies to alerts only the relative rule raises.
    relative_extra = apply_cooldown(predictions, flagged & ~absolute, cooldown_hours)

    days = household_days(predictions)

    def per_day(alerts):
        return (pd.Series(alerts).groupby(predictions["household"].to_numpy()).sum() / days).rename(None)

    return {
        "absolute": per_day(absolute),
        "relative_alone": per_day(apply_cooldown(predictions, flagged, cooldown_hours)),
        "relative_alone_no_cooldown": per_day(flagged),
        "relative_extra": per_day(relative_extra),
        "both": per_day(absolute | relative_extra),
    }


def summary(rates: pd.Series) -> str:
    return f"{rates.mean():.3f} (median {rates.median():.3f}, max {rates.max():.3f})"


def results_section(title, note, predictions):
    chosen = alert_rates(predictions, **DEFAULTS)
    households = len(chosen["absolute"])

    grid_rows = []

    for high_ratio, floor_kwh, cooldown_hours in product(HIGH_RATIOS, FLOORS_KWH, COOLDOWNS_HOURS):
        rates = alert_rates(predictions, high_ratio, floor_kwh, cooldown_hours, DEFAULTS["min_samples"])
        is_default = (high_ratio, floor_kwh, cooldown_hours) == (
            DEFAULTS["high_ratio"], DEFAULTS["floor_kwh"], DEFAULTS["cooldown_hours"]
        )
        mark = "**" if is_default else ""

        grid_rows.append([
            f"{mark}{high_ratio}{mark}",
            f"{mark}{floor_kwh}{mark}",
            f"{mark}{cooldown_hours:g}{mark}",
            f"{rates['relative_alone'].mean():.3f}",
            f"{rates['relative_extra'].mean():.3f}",
            f"{rates['both'].mean():.3f}",
            f"{rates['both'].mean() / rates['absolute'].mean():.2f}",
            f"{int((rates['both'] >= 1 / 7).sum())} of {households}",
        ])

    return chosen, f"""## {title}

{note}

Alerts per household and day for the defaults (high-ratio = {DEFAULTS["high_ratio"]}, floor-kwh = {DEFAULTS["floor_kwh"]},
cooldown = {DEFAULTS["cooldown_hours"]:g} h, min-samples = {DEFAULTS["min_samples"]}), mean over households:

{table(["Rule", "Alerts per household and day"], [
        ["absolute rule", summary(chosen["absolute"])],
        ["relative rule on its own, no cooldown", summary(chosen["relative_alone_no_cooldown"])],
        ["relative rule on its own, with cooldown", summary(chosen["relative_alone"])],
        ["added by the relative rule on top of the absolute rule (with cooldown)", summary(chosen["relative_extra"])],
        ["both rules, as the decision service runs them", summary(chosen["both"])],
    ])}

Both rules together raise {chosen["both"].mean() / chosen["absolute"].mean():.2f} times the alerts of the absolute rule
alone. Households with at least one alert a week: {int((chosen["absolute"] >= 1 / 7).sum())} of {households} under the
absolute rule, {int((chosen["both"] >= 1 / 7).sum())} of {households} under both.

Other settings (mean alerts per household and day; the defaults are in bold):

{table(["high-ratio", "floor-kwh", "cooldown (h)", "relative rule on its own", "added on top of the absolute rule", "both rules", "both / absolute", "households with ≥ 1 alert a week"], grid_rows)}
"""


def choice_section(model_predictions, persistence_predictions):
    def volumes(predictions, settings):
        rates = alert_rates(predictions, **settings)
        return {
            "absolute": rates["absolute"].mean(),
            "added": rates["relative_extra"].mean(),
            "factor": rates["both"].mean() / rates["absolute"].mean(),
            "weekly": int((rates["both"] >= 1 / 7).sum()),
            "weekly_absolute": int((rates["absolute"] >= 1 / 7).sum()),
            "households": len(rates["both"]),
        }

    first = volumes(model_predictions, FIRST_PROPOSAL)
    forecast_driven = int((
        (alert_rates(model_predictions, **FIRST_PROPOSAL)["relative_extra"] > 1)
        & (alert_rates(persistence_predictions, **FIRST_PROPOSAL)["relative_extra"] < 1 / 20)
    ).sum())
    chosen = volumes(model_predictions, DEFAULTS)
    chosen_persistence = volumes(persistence_predictions, DEFAULTS)
    weekly = volumes(model_predictions, WEEKLY_ALTERNATIVE)

    floor_rows = []

    for floor_kwh in FLOORS_KWH:
        by_model = volumes(model_predictions, {**DEFAULTS, "floor_kwh": floor_kwh})
        by_persistence = volumes(persistence_predictions, {**DEFAULTS, "floor_kwh": floor_kwh})
        mark = "**" if floor_kwh == DEFAULTS["floor_kwh"] else ""

        floor_rows.append([
            f"{mark}{floor_kwh}{mark}",
            f"{by_model['added']:.3f}",
            f"{by_model['factor']:.2f}",
            f"{by_model['weekly']} of {by_model['households']}",
            f"{by_persistence['added']:.3f}",
            f"{by_persistence['factor']:.2f}",
        ])

    return f"""## Choice of the defaults

The first proposal was high-ratio = {FIRST_PROPOSAL["high_ratio"]}, floor-kwh = {FIRST_PROPOSAL["floor_kwh"]},
cooldown = {FIRST_PROPOSAL["cooldown_hours"]:g} h. With the shipped model it adds {first["added"]:.2f} alerts per household and day to the
{first["absolute"]:.3f} of the absolute rule: {first["factor"]:.0f} times the volume, and {first["weekly"]} of {first["households"]} households
get an alert at least once a week. {forecast_driven} of these households get more than one such alert a day
from the shipped model and fewer than one in 20 days from persistence, which points at the forecast rather
than at their consumption.

The floor is what decides the volume (high-ratio = {DEFAULTS["high_ratio"]}, cooldown = {DEFAULTS["cooldown_hours"]:g} h):

{table(["floor-kwh", "model: added by the relative rule per household and day", "model: both / absolute", "model: households with ≥ 1 alert a week", "persistence: added per household and day", "persistence: both / absolute"], floor_rows)}

The requirement was that the relative rule must not multiply the alert volume. The default is therefore
**floor-kwh = {DEFAULTS["floor_kwh"]}** (ratios and cooldown as proposed): both rules together raise {chosen["factor"]:.2f} times the alerts
of the absolute rule with the shipped model and {chosen_persistence["factor"]:.2f} times with persistence.

What that costs: the absolute rule fires once the upper end of the forecast interval reaches
{ABSOLUTE_HIGH_KWH} kWh, so with this floor the relative rule is left with a narrow band of forecasts. It adds
{chosen["added"]:.3f} alerts per household and day (one per household every {1 / chosen["added"]:.0f} days) and otherwise only raises
the severity of alerts the absolute rule raises anyway. A relative rule that reaches the households the
absolute rule never sees needs a lower floor and then multiplies the volume: floor-kwh = {WEEKLY_ALTERNATIVE["floor_kwh"]} with a
cooldown of {WEEKLY_ALTERNATIVE["cooldown_hours"]:g} h gives about one alert per household and week ({weekly["added"]:.3f} per day,
{weekly["weekly"]} of {weekly["households"]} households at least weekly) at {weekly["factor"]:.1f} times the volume. The base is small: with the
shipped model the absolute rule raises {chosen["absolute"]:.3f} alerts per household and day and reaches
{chosen["weekly_absolute"]} of {chosen["households"]} households once a week or more. Which of the two is wanted is a product decision;
all four settings are properties of the decision service (`app.decision.relative.*`).
"""


def write_report(output, data_name, readings, forecasts, smoothing):
    """forecasts: {"persistence": frame, "model": frame}"""

    predictions = {name: predictions_with_typical(readings, forecast, smoothing) for name, forecast in forecasts.items()}
    days = household_days(predictions["persistence"])

    model_rates, model_section = results_section(
        "Shipped model as the prediction",
        "The forecast and the upper end of its 95 % interval come from the shipped electricity model, as in the "
        "running system. A forecast is made wherever the 24 readings before it are an unbroken run "
        f"({len(predictions['model']):,} forecasts).",
        predictions["model"],
    )
    persistence_rates, persistence_section = results_section(
        "Persistence as the prediction",
        "The prediction for a half hour is the reading of the half hour before, without an interval. It is as "
        "spiky as the consumption itself, so it shows what a forecast that follows every peak would do "
        f"({len(predictions['persistence']):,} forecasts).",
        predictions["persistence"],
    )

    household_rows = [
        [
            household,
            f"{days[household]:.0f}",
            f"{model_rates['absolute'][household]:.3f}",
            f"{model_rates['relative_extra'][household]:.3f}",
            f"{model_rates['both'][household]:.3f}",
            f"{persistence_rates['absolute'][household]:.3f}",
            f"{persistence_rates['relative_extra'][household]:.3f}",
            f"{persistence_rates['both'][household]:.3f}",
        ]
        for household in model_rates["both"].sort_values(ascending=False).index
    ]

    text = f"""# Electricity alerts: absolute and relative rule, alerts per household and day

Generated by `AI/Evaluation/electricity_alert_rate.py`; do not edit by hand.

```bash
python -m AI.Evaluation.electricity_alert_rate --data-path datasets/sample/{data_name}
```

## What was measured

- {len(days)} households of `{data_name}`, {len(readings):,} half-hourly readings, {days.sum():,.0f} household-days
  ({days.min():.0f} … {days.max():.0f} days per household). Readings with the value `Null` and repeated timestamps
  are dropped.
- The typical value is computed by the application's `TypicalProfile` (smoothing = {smoothing}) from the readings
  before the forecast, exactly as the AI service publishes it. The first {DEFAULTS["min_samples"]} days of a
  household have no relative alerts.
- Absolute rule: alert when the forecast or the upper end of its interval is at least {ABSOLUTE_HIGH_KWH} kWh per
  half hour. Relative rule: alert when the forecast is at least `high-ratio` times the typical value, the
  typical value has at least {DEFAULTS["min_samples"]} readings behind it and the forecast is at least `floor-kwh`.
  The cooldown applies, as in the decision service, to alerts that only the relative rule raises.
- These are alert volumes, not detection quality: nothing here says which of the alerts are useful. The
  households of the sample were not used to choose anything but these alert settings.

{choice_section(predictions["model"], predictions["persistence"])}
{model_section}
{persistence_section}
## Per household (defaults)

Alerts per day: absolute rule, added by the relative rule, both; first with the shipped model, then with persistence.

{table(["Household", "Days", "model: absolute", "added by relative", "both", "persistence: absolute", "added by relative", "both"], household_rows)}
"""

    with open(output, "w", encoding="utf-8") as file:
        file.write(text)

    return model_rates, persistence_rates


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-path", required=True, help="CSV with LCLid, DateTime and the half-hourly kWh")
    parser.add_argument("--output", default=str(Path(__file__).with_name("ELECTRICITY_ALERT_REPORT.md")))
    args = parser.parse_args(argv)

    logging.disable(logging.INFO)
    energy_service = RequestManager().energy_service
    smoothing = energy_service.config["raw"].get("typical", {}).get("smoothing", 0.1)

    readings = load_readings(args.data_path)
    forecasts = {"persistence": persistence_forecast(readings), "model": model_forecast(readings, energy_service)}
    rates = write_report(args.output, Path(args.data_path).name, readings, forecasts, smoothing)

    for name, by_rule in zip(("model", "persistence"), rates):
        for rule, values in by_rule.items():
            print(f"{name} {rule}: {summary(values)}")

    print(f"Report written to {args.output}")


if __name__ == "__main__":
    main()
