"""Append-only global trial ledger for multiple-testing accounting."""
from datetime import datetime, timezone
import json
from pathlib import Path
import re

from core.config.paths import PROJECT_ROOT
from core.data.store import json_text

DEFAULT_LEDGER_PATH = PROJECT_ROOT / "factor_research" / "experiments" / "trial_ledger.jsonl"
_LABEL_HORIZON = re.compile(r"_(\d+)\Z")


def ledger_path_for_experiment(root: Path | str) -> Path:
    """Resolve `<experiments>/trial_ledger.jsonl` from `<experiments>/<factor_id>/<exp_id>`."""
    root = Path(root).resolve()
    return root.parent.parent / "trial_ledger.jsonl"


def _row_horizon(row: dict) -> int | None:
    if "horizon" in row and row["horizon"] is not None:
        return int(row["horizon"])
    label_id = str(row.get("label_id") or "")
    match = _LABEL_HORIZON.search(label_id)
    return int(match.group(1)) if match else None


def horizon_metrics(rows, horizons=(5, 20)) -> dict:
    """Extract primary-horizon RankIC and NW t from factor_summary-like rows."""
    wanted = set(horizons)
    metrics = {}
    for row in rows or []:
        horizon = _row_horizon(row)
        if horizon in wanted:
            metrics[f"h{horizon}_rank_ic"] = row.get("rank_ic_mean")
            metrics[f"h{horizon}_nw_t"] = row.get("rank_ic_t_stat")
    return metrics


def append_ledger(
    path: Path | str | None = None,
    *,
    factor_id: str,
    source: str,
    experiment_id: str | None = None,
    params: dict | None = None,
    universe: str | None = None,
    code_sha256: str | None = None,
    data_version: str | None = None,
    metrics: dict | None = None,
) -> dict:
    """Append one immutable trial record to trial_ledger.jsonl."""
    if source not in ("experiment", "quick_eval"):
        raise ValueError(f"Unsupported trial ledger source: {source!r}")
    target = Path(path) if path is not None else DEFAULT_LEDGER_PATH
    metrics = dict(metrics or {})
    record = {
        "logged_at_utc": datetime.now(timezone.utc).isoformat(),
        "factor_id": factor_id,
        "source": source,
        "experiment_id": experiment_id,
        "params": dict(params or {}),
        "universe": universe,
        "code_sha256": code_sha256,
        "data_version": data_version,
        "h5_rank_ic": metrics.get("h5_rank_ic"),
        "h5_nw_t": metrics.get("h5_nw_t"),
        "h20_rank_ic": metrics.get("h20_rank_ic"),
        "h20_nw_t": metrics.get("h20_nw_t"),
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(json.loads(json_text(record)), ensure_ascii=False, sort_keys=False)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    return record


def read_ledger(path: Path | str | None = None) -> list[dict]:
    """Read all trial records from trial_ledger.jsonl in append order."""
    target = Path(path) if path is not None else DEFAULT_LEDGER_PATH
    if not target.is_file():
        return []
    rows = []
    for line in target.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if text:
            rows.append(json.loads(text))
    return rows


def count_trials(path: Path | str | None = None, factor_id: str | None = None) -> int:
    """Count cumulative trials for one factor_id (or all factors when factor_id is None)."""
    rows = read_ledger(path)
    if factor_id is None:
        return len(rows)
    return sum(1 for row in rows if row.get("factor_id") == factor_id)
