"""The two reference forecasts every table carries: persistence and seasonal naive."""

from AI.Experiments.features import last_known, seasonal_naive


def _result(forecast, rows, splits):
    return {
        "predictions": {split: forecast[rows.of(split)] for split in splits},
        "seconds": 0.0,
        "size": "no parameters",
        "parameters": 0,
        "latency_ms": 0.0,
    }


def fit_predict_persistence(context, config, seed, splits=("val",)):
    return _result(last_known(context.panel, context.horizon), context.rows, splits)


def fit_predict_seasonal_naive(context, config, seed, splits=("val",)):
    return _result(seasonal_naive(context.panel, context.horizon), context.rows, splits)
