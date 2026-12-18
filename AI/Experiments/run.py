"""
Entry point of the forecasting experiments.

    python -m AI.Experiments.run select --task traffic --traffic-csv PATH [--candidates xgb,lstm]
    python -m AI.Experiments.run final  --task traffic --traffic-csv PATH [--candidates xgb,lstm]
    python -m AI.Experiments.run report --task traffic --traffic-csv PATH

`select` compares the variants of a candidate on the validation split only and stores the
winner. `final` trains the stored winner once per seed and scores the test split; it refuses
to score a candidate twice. `report` turns the stored predictions into the tables.
"""

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

from AI.Experiments import MAX_THREADS
from AI.Experiments.candidates import CANDIDATES, Context
from AI.Experiments.data import evaluation_rows, load_electricity, load_traffic, seen_mask
from AI.Experiments.protocol import TASKS

SEEDS = (0, 1, 2)
DEFAULT_ELECTRICITY = "datasets/sample/LCL-June2015v2_0.csv"
DEFAULT_OUT = Path(__file__).resolve().parent / "runs"


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("stage", choices=("select", "final", "report"))
    parser.add_argument("--task", choices=sorted(TASKS), required=True)
    parser.add_argument("--candidates", default="all", help="comma-separated names, or 'all'")
    parser.add_argument("--horizon", type=int, default=1, help="steps ahead (1 = the task the service solves)")
    parser.add_argument("--electricity-csv", nargs="+", default=[DEFAULT_ELECTRICITY])
    parser.add_argument("--traffic-csv", help="path to traffic.csv (no default)")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="directory for predictions and tables")
    parser.add_argument("--tag", default="main", help="keeps runs on other data apart, e.g. 'six-files'")
    parser.add_argument("--selection-tag", default=None,
                        help="final: reuse the variants chosen under this tag instead of selecting again")
    parser.add_argument("--seeds", default=None,
                        help="final: comma-separated seeds for trained candidates, e.g. '0' when three do not fit")
    parser.add_argument("--device", default=None, help="cuda or cpu; default: cuda when available")
    parser.add_argument("--force", action="store_true", help="redo a stored selection / final run")

    return parser.parse_args(argv)


def load_context(args) -> Context:
    if args.task == "traffic":
        if not args.traffic_csv:
            sys.exit("--traffic-csv is required for the traffic task")

        panel = load_traffic(args.traffic_csv)
    else:
        panel = load_electricity(args.electricity_csv)

    return Context(panel=panel, rows=evaluation_rows(panel), horizon=args.horizon, device=pick_device(args.device))


def pick_device(requested):
    try:
        import torch
    except ImportError:
        return requested or "cpu"

    torch.set_num_threads(MAX_THREADS)

    return requested or ("cuda" if torch.cuda.is_available() else "cpu")


def run_directory(args, tag=None) -> Path:
    path = Path(args.out) / (tag or args.tag) / args.task / f"h{args.horizon}"
    path.mkdir(parents=True, exist_ok=True)

    return path


def chosen_candidates(args):
    names = list(CANDIDATES) if args.candidates == "all" else args.candidates.split(",")
    unknown = [name for name in names if name not in CANDIDATES]

    if unknown:
        sys.exit(f"Unknown candidates {unknown}; known: {sorted(CANDIDATES)}")

    return [CANDIDATES[name] for name in names if args.horizon == 1 or not CANDIDATES[name].one_step_only]


def chosen_seeds(requested, seeded: bool) -> tuple:
    """Seeds of the final runs: the three protocol seeds unless fewer were asked for; one if unseeded."""

    if not seeded:
        return SEEDS[:1]

    if not requested:
        return SEEDS

    seeds = tuple(dict.fromkeys(int(seed) for seed in requested.split(",")))
    unknown = [seed for seed in seeds if seed not in SEEDS]

    if unknown:
        sys.exit(f"Unknown seeds {unknown}; the protocol seeds are {list(SEEDS)}")

    return seeds


def data_description(args, context: Context) -> dict:
    files = [args.traffic_csv] if args.task == "traffic" else args.electricity_csv

    return {
        "files": [Path(f).name for f in files],
        "rows": {split: int(len(context.rows.of(split))) for split in ("train", "val", "test")},
        "seen_entities": len(context.rows.seen_entities),
        "unseen_entities": list(context.rows.unseen_entities),
    }


def selection_mae(context: Context, prediction, sampled: bool = False) -> float:
    """
    Validation MAE over the entities that have training rows: the only signal for choices.
    A missing prediction is an error unless the candidate declares that it only predicts a
    sample of the validation rows.
    """

    rows = context.rows
    seen = seen_mask(context.panel, rows.val, rows.seen_entities)
    error = np.abs(context.panel.observed[rows.val] - prediction)[seen]

    if not sampled and np.isnan(error).any():
        raise ValueError("A candidate returned no prediction for some validation rows")

    return float(np.nanmean(error))


def select(args, context: Context) -> None:
    directory = run_directory(args)

    for candidate in chosen_candidates(args):
        path = directory / f"select_{candidate.name}.json"
        configurations = candidate.configurations(context.panel.task.name, context.horizon)

        if path.exists() and not args.force:
            print(f"[select] {candidate.name}: already stored in {path.name}")
            continue

        results = {}

        for name, config in configurations.items():
            if len(configurations) == 1:
                break

            started = time.perf_counter()
            out = candidate.fit_predict(context, config, SEEDS[0], ("val",))
            results[name] = {
                "config": config,
                "val_mae": selection_mae(context, out["predictions"]["val"], candidate.samples_validation),
                "train_seconds": out["seconds"],
                "size": out["size"],
                "latency_ms": out.get("latency_ms"),
                "batch_us_per_prediction": out.get("batch_us_per_prediction"),
                "notes": out.get("notes"),
            }
            print(f"[select] {candidate.name} {name}: val MAE {results[name]['val_mae']:.4f} "
                  f"({time.perf_counter() - started:.0f} s, {out['size']})", flush=True)

        if results:
            winner = min(results, key=lambda name: results[name]["val_mae"])
        else:
            winner = next(iter(configurations))

        path.write_text(json.dumps({
            "candidate": candidate.name,
            "seed": SEEDS[0],
            "chosen": winner,
            "chosen_config": configurations[winner],
            "variants": results,
            "data": data_description(args, context),
        }, indent=2))
        print(f"[select] {candidate.name}: chose {winner}", flush=True)


def final(args, context: Context) -> None:
    directory = run_directory(args)

    for candidate in chosen_candidates(args):
        selection_path = run_directory(args, args.selection_tag) / f"select_{candidate.name}.json"
        meta_path = directory / f"final_{candidate.name}.json"

        if meta_path.exists() and not args.force:
            print(f"[final] {candidate.name}: already scored, see {meta_path.name}")
            continue

        if not selection_path.exists():
            sys.exit(f"{candidate.name} has no stored selection; run the select stage first")

        selection = json.loads(selection_path.read_text())
        config = selection["chosen_config"]
        seeds = chosen_seeds(args.seeds, candidate.seeded)

        runs, arrays = [], {}

        for seed in seeds:
            out = candidate.fit_predict(context, config, seed, ("val", "test"))
            arrays[f"val_{seed}"] = out["predictions"]["val"]
            arrays[f"test_{seed}"] = out["predictions"]["test"]
            runs.append({
                "seed": seed,
                "val_mae": selection_mae(context, out["predictions"]["val"], candidate.samples_validation),
                "train_seconds": out["seconds"],
                "size": out["size"],
                "parameters": out.get("parameters"),
                "latency_ms": out.get("latency_ms"),
                "batch_us_per_prediction": out.get("batch_us_per_prediction"),
                "notes": out.get("notes"),
            })
            print(f"[final] {candidate.name} seed {seed}: val MAE {runs[-1]['val_mae']:.4f}, "
                  f"trained in {out['seconds']:.0f} s", flush=True)

        np.savez_compressed(directory / f"final_{candidate.name}.npz", **arrays)
        meta_path.write_text(json.dumps({
            "candidate": candidate.name,
            "label": candidate.label,
            "kind": candidate.kind,
            "variant": selection["chosen"],
            "selected_under_tag": args.selection_tag or args.tag,
            "config": config,
            "seeds": list(seeds),
            "runs": runs,
            "data": data_description(args, context),
        }, indent=2))


def report(args, context: Context) -> None:
    from AI.Experiments.report import build_report

    directory = run_directory(args)
    text = build_report(context, directory)
    (directory / "report.md").write_text(text)
    print(text)


def main(argv=None):
    args = parse_args(argv)
    context = load_context(args)

    {"select": select, "final": final, "report": report}[args.stage](args, context)


if __name__ == "__main__":
    main()
