"""The candidates of the comparison and what the runner needs to know about each."""

from dataclasses import dataclass, field
from importlib import import_module

from AI.Experiments.data import Panel, Rows

KINDS = ("baseline", "shipped", "boosted", "neural", "pretrained")
NON_NEURAL_KINDS = ("baseline", "shipped", "boosted")


@dataclass
class Context:
    """One task at one horizon; candidates share the cached pieces."""

    panel: Panel
    rows: Rows
    horizon: int = 1
    device: str = "cpu"
    cache: dict = field(default_factory=dict)

    def window_source(self):
        from AI.Experiments.neural import WindowSource

        if "window_source" not in self.cache:
            self.cache["window_source"] = WindowSource(self.panel, self.horizon, self.device)

        return self.cache["window_source"]


@dataclass(frozen=True)
class Candidate:
    """
    fit_predict(context, config, seed, splits) lives in `module` under the name `function`;
    `variants` names the module function listing the configurations compared on validation.
    """

    name: str
    label: str
    kind: str
    module: str
    function: str
    variants: str = ""
    seeded: bool = True
    one_step_only: bool = False
    # True when the candidate predicts only a sample of the validation rows (NaN elsewhere).
    samples_validation: bool = False
    # Name of the candidate this one is a variation of; the report gives their difference per entity.
    refines: str = ""

    def fit_predict(self, context, config, seed, splits):
        return getattr(import_module(self.module), self.function)(context, config, seed, splits)

    def configurations(self, task_name: str, horizon: int) -> dict:
        if not self.variants:
            return {"default": {}}

        return getattr(import_module(self.module), self.variants)(task_name, horizon)


_BOOSTED = "AI.Experiments.boosted"
_BASELINES = "AI.Experiments.baselines"

CANDIDATES = {candidate.name: candidate for candidate in (
    Candidate("persistence", "Persistence (last value)", "baseline", _BASELINES, "fit_predict_persistence",
              seeded=False),
    Candidate("seasonal_naive", "Seasonal naive", "baseline", _BASELINES, "fit_predict_seasonal_naive",
              seeded=False),
    Candidate("shipped", "Shipped weights (as committed)", "shipped", _BOOSTED, "fit_predict_shipped",
              seeded=False, one_step_only=True),
    Candidate("shipped_retrained", "Shipped recipe, retrained on the protocol split", "shipped", _BOOSTED,
              "fit_predict_shipped_style", one_step_only=True),
    Candidate("xgb", "XGBoost, global, rich features", "boosted", _BOOSTED, "fit_predict_rich", "variants"),
    Candidate("lstm", "LSTM", "neural", "AI.Experiments.lstm", "fit_predict", "variants"),
    Candidate("patchtst", "PatchTST-style", "neural", "AI.Experiments.patchtst", "fit_predict", "variants"),
    Candidate("dlinear", "DLinear", "neural", "AI.Experiments.linear_mlp", "fit_predict_dlinear", "variants"),
    Candidate("tide", "TiDE-style", "neural", "AI.Experiments.linear_mlp", "fit_predict_tide", "variants"),
    Candidate("efficanet", "EffiCANet-style", "neural", "AI.Experiments.efficanet", "fit_predict", "variants"),
    Candidate("chronos_bolt", "Chronos-Bolt (zero-shot)", "pretrained", "AI.Experiments.foundation", "fit_predict",
              "bolt_variants", seeded=False, samples_validation=True),
    Candidate("chronos2", "Chronos-2 (zero-shot)", "pretrained", "AI.Experiments.foundation", "fit_predict",
              "chronos2_variants", seeded=False, samples_validation=True),
    Candidate("chronos2_finetuned", "Chronos-2 (fine-tuned)", "pretrained", "AI.Experiments.finetuned", "fit_predict",
              "variants", samples_validation=True, refines="chronos2"),
)}
