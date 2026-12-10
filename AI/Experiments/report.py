"""Turns the stored predictions of the final runs into the markdown tables of RESULTS.md."""

import json
from pathlib import Path

import numpy as np
import pandas as pd

from AI.Experiments import metrics
from AI.Experiments.candidates import CANDIDATES, NON_NEURAL_KINDS
from AI.Experiments.data import seen_mask

REFERENCE = "persistence"
PAIRWISE_KINDS = ("boosted", "neural", "pretrained")
N_BOOT = 2000


def load_finals(directory: Path) -> dict:
    """Stored final runs in the order of the candidate registry."""

    finals = {}

    for name in CANDIDATES:
        meta_path = directory / f"final_{name}.json"

        if not meta_path.exists():
            continue

        meta = json.loads(meta_path.read_text())
        arrays = np.load(directory / f"final_{name}.npz")

        finals[name] = {
            "meta": meta,
            "val": [arrays[f"val_{seed}"] for seed in meta["seeds"]],
            "test": [arrays[f"test_{seed}"] for seed in meta["seeds"]],
        }

    return finals


def best_non_neural(finals: dict) -> str:
    """Chosen on validation, like every other choice."""

    eligible = [name for name, final in finals.items() if final["meta"]["kind"] in NON_NEURAL_KINDS]

    return min(eligible, key=lambda name: np.mean([run["val_mae"] for run in finals[name]["meta"]["runs"]]))


def interval_text(interval: dict, digits: int) -> str:
    text = f"{interval['difference']:+.{digits}f} [{interval['low']:+.{digits}f}, {interval['high']:+.{digits}f}]"

    if not metrics.excludes_zero(interval):
        return text + " n.s."

    return text


def group_summary(y, entity_names, days, finals, group, comparator, digits) -> tuple:
    """Overall table rows and the per-entity MAE frame for the test rows selected by `group`."""

    errors = {
        name: metrics.mean_absolute_errors(y[group], [p[group] for p in final["test"]])
        for name, final in finals.items()
    }
    reference = errors[REFERENCE]
    reference_mae = float(reference.mean())
    comparator_label = finals[comparator]["meta"]["label"]

    rows, per_entity = [], {}

    for name, final in finals.items():
        meta, error = final["meta"], errors[name]

        if np.isnan(error).any():
            rows.append({"Candidate": meta["label"], "Test MAE": "cannot serve these entities"})
            continue

        seed_mae = [metrics.mae(y[group], p[group]) for p in final["test"]]
        seed_rmse = [metrics.rmse(y[group], p[group]) for p in final["test"]]
        table = metrics.per_entity_table(entity_names[group], error, reference)
        per_entity[meta["label"]] = table["mae"]

        row = {
            "Candidate": meta["label"],
            "Kind": meta["kind"],
            "Test MAE": f"{np.mean(seed_mae):.{digits}f}",
            "Seed sd": f"{np.std(seed_mae):.{digits}f}" if len(seed_mae) > 1 else "-",
            "Test RMSE": f"{np.mean(seed_rmse):.{digits}f}",
            "Skill": f"{metrics.skill(float(np.mean(seed_mae)), reference_mae):+.3f}",
            "dMAE vs persistence [95 %]": "-",
            f"dMAE vs {comparator_label} [95 %]": "-",
            "Entities better than persistence": f"{int((table['mae'] < table['reference_mae']).sum())}/{len(table)}",
            f"Entities better than {comparator_label}": "-",
            "Worst entity (skill)": f"{table['skill'].idxmin()} ({table['skill'].min():+.2f})",
        }

        if name != REFERENCE:
            row["dMAE vs persistence [95 %]"] = interval_text(
                metrics.block_bootstrap_mae_difference(error, reference, days[group], N_BOOT), digits)

        if name != comparator:
            row[f"dMAE vs {comparator_label} [95 %]"] = interval_text(
                metrics.block_bootstrap_mae_difference(error, errors[comparator], days[group], N_BOOT), digits)
            against = metrics.per_entity_table(entity_names[group], error, errors[comparator])
            row[f"Entities better than {comparator_label}"] = f"{int(metrics.share_better(against) * len(against))}/{len(against)}"

        rows.append(row)

    return pd.DataFrame(rows).fillna(""), pd.DataFrame(per_entity), errors


def pairwise_table(errors: dict, finals: dict, days, digits: int) -> pd.DataFrame:
    """
    MAE of the row candidate minus MAE of the column candidate for the learned candidates,
    with "n.s." where the block-bootstrap interval of that paired difference contains 0.
    """

    names = [
        name for name, final in finals.items()
        if final["meta"]["kind"] in PAIRWISE_KINDS and not np.isnan(errors[name]).any()
    ]
    rows = []

    for a in names:
        row = {"Row minus column": finals[a]["meta"]["label"]}

        for b in names:
            if a == b:
                row[b] = "-"
                continue

            interval = metrics.block_bootstrap_mae_difference(errors[a], errors[b], days, N_BOOT)
            row[b] = f"{interval['difference']:+.{digits}f}" + ("" if metrics.excludes_zero(interval) else " n.s.")

        rows.append(row)

    return pd.DataFrame(rows)


def refinement_table(y, entity_names, days, seen, finals: dict, name: str, comparator: str, digits: int) -> pd.DataFrame:
    """
    A candidate against the one it refines (fine-tuned against zero-shot) and against the
    comparator: MAE and the block-bootstrap interval of each difference, for the entities with
    training rows together, the unseen ones together and every entity by itself.
    """

    base = CANDIDATES[name].refines
    error, base_error, comparator_error = (
        metrics.mean_absolute_errors(y, finals[other]["test"]) for other in (name, base, comparator))
    labels = {other: finals[other]["meta"]["label"] for other in (name, base, comparator)}

    groups = [("all with training rows", seen)]

    if (~seen).any():
        groups.append(("all unseen", ~seen))

    groups += [(entity, entity_names == entity) for entity in sorted(set(entity_names))]
    rows = []

    for title, group in groups:
        rows.append({
            "Entity": title,
            "Test rows": f"{int(group.sum()):,}",
            f"MAE {labels[name]}": f"{error[group].mean():.{digits}f}",
            f"MAE {labels[base]}": f"{base_error[group].mean():.{digits}f}",
            f"dMAE vs {labels[base]} [95 %]": interval_text(
                metrics.block_bootstrap_mae_difference(error[group], base_error[group], days[group], N_BOOT), digits),
            f"MAE {labels[comparator]}": f"{comparator_error[group].mean():.{digits}f}",
            f"dMAE vs {labels[comparator]} [95 %]": interval_text(
                metrics.block_bootstrap_mae_difference(error[group], comparator_error[group], days[group], N_BOOT),
                digits),
        })

    return pd.DataFrame(rows)


def mean_note(notes: list, key: str, decimals: int) -> str:
    values = [note[key] for note in notes if note.get(key) is not None]

    return f"{np.mean(values):.{decimals}f}" if values else "-"


def cost_table(finals: dict, digits: int) -> pd.DataFrame:
    rows = []

    for final in finals.values():
        meta = final["meta"]
        runs = meta["runs"]
        latency = [run["latency_ms"] for run in runs if run.get("latency_ms") is not None]
        batch = [run["batch_us_per_prediction"] for run in runs if run.get("batch_us_per_prediction") is not None]
        parameters = runs[0].get("parameters")
        notes = [run.get("notes") or {} for run in runs]

        rows.append({
            "Candidate": meta["label"],
            "Chosen variant": meta["variant"],
            "Val MAE (seeds)": " / ".join(f"{run['val_mae']:.{digits}f}" for run in runs),
            "Size": runs[0]["size"],
            "Parameters": "-" if parameters is None else f"{parameters:,}",
            "Train s (mean)": f"{np.mean([run['train_seconds'] for run in runs]):.1f}",
            "Peak GPU MiB while training": mean_note(notes, "peak_gpu_mib", 0),
            "ms per single prediction (1 CPU thread)": f"{np.mean(latency):.2f}" if latency else "-",
            "ms per single prediction (GPU)": mean_note(
                [note for note in notes if note.get("device") != "cpu"], "latency_ms_on_device", 2),
            "us per prediction, batched": f"{np.mean(batch):.1f}" if batch else "-",
            "Training stopped by": ", ".join(sorted({note["stopped_by"] for note in notes if "stopped_by" in note})) or "-",
        })

    return pd.DataFrame(rows)


def selection_table(directory: Path, digits: int) -> pd.DataFrame:
    rows = []

    for name, candidate in CANDIDATES.items():
        path = directory / f"select_{name}.json"

        if not path.exists():
            continue

        selection = json.loads(path.read_text())

        for variant, result in selection["variants"].items():
            rows.append({
                "Candidate": candidate.label,
                "Variant": variant,
                "Val MAE": f"{result['val_mae']:.{digits}f}",
                "Train s": f"{result['train_seconds']:.0f}",
                "Chosen": "yes" if variant == selection["chosen"] else "",
            })

    return pd.DataFrame(rows)


def to_markdown(frame: pd.DataFrame, index: bool = False) -> str:
    if index:
        frame = frame.reset_index()

    header = "| " + " | ".join(str(c) for c in frame.columns) + " |"
    rule = "|" + "|".join(" --- " for _ in frame.columns) + "|"
    body = ["| " + " | ".join(str(v) for v in row) + " |" for row in frame.itertuples(index=False)]

    return "\n".join([header, rule] + body)


def build_report(context, directory: Path) -> str:
    panel, rows = context.panel, context.rows
    digits = 4 if panel.task.name == "electricity" else 3
    finals = load_finals(Path(directory))

    if REFERENCE not in finals:
        raise SystemExit("The persistence baseline has no final run yet")

    y = panel.observed[rows.test]
    entity_names = panel.entity_names(rows.test)
    days = pd.DatetimeIndex(panel.timestamp[rows.test]).normalize().to_numpy()
    seen = seen_mask(panel, rows.test, rows.seen_entities)
    comparator = best_non_neural(finals)

    parts = [
        f"### {panel.task.name}, horizon {context.horizon} step(s)",
        "",
        f"Rows: train {len(rows.train):,}, validation {len(rows.val):,}, test {len(rows.test):,}; "
        f"{len(rows.seen_entities)} entities with training rows, unseen: {list(rows.unseen_entities) or 'none'}. "
        f"Test days (bootstrap blocks): {len(np.unique(days))}. "
        f"Best non-neural candidate on validation: {finals[comparator]['meta']['label']}.",
        "",
    ]

    groups = [("Entities with training rows", seen)]

    if rows.unseen_entities:
        groups.append((f"Unseen entities {list(rows.unseen_entities)} (no training rows)", ~seen))

    per_entity_frames = []

    for title, group in groups:
        overall, per_entity, errors = group_summary(y, entity_names, days, finals, group, comparator, digits)
        per_entity_frames.append(per_entity)
        parts += [f"#### {title} ({int(group.sum()):,} test rows)", "", to_markdown(overall), ""]

        pairs = pairwise_table(errors, finals, days[group], digits)

        if len(pairs) > 1:
            parts += [f"#### Paired MAE differences, {title[0].lower()}{title[1:]}", "", to_markdown(pairs), ""]

    per_entity = pd.concat(per_entity_frames).map(lambda value: "-" if pd.isna(value) else f"{value:.{digits}f}")
    per_entity.index.name = "Entity"
    parts += ["#### Test MAE per entity (mean over seeds)", "", to_markdown(per_entity, index=True), ""]

    for name, final in finals.items():
        base = CANDIDATES[name].refines

        if base in finals:
            table = refinement_table(y, entity_names, days, seen, finals, name, comparator, digits)
            parts += [f"#### {final['meta']['label']} against {finals[base]['meta']['label']}, per entity", "",
                      to_markdown(table), ""]

    parts += ["#### Size, training time and inference time", "", to_markdown(cost_table(finals, digits)), ""]

    selection = selection_table(Path(directory), digits)

    if len(selection):
        parts += ["#### Variants compared on the validation split (seed 0)", "", to_markdown(selection), ""]

    return "\n".join(parts)
