"""In-memory, strictly in-sample quick evaluation for factor iteration."""
from contextlib import nullcontext
from datetime import date, datetime
import hashlib
import re

import numpy as np
import pandas as pd

from core.config import load_paths
from core.config.settings import load_settings
from core.data.store import Store, date_sql, qs
from core.evaluation.builder import _group_count
from core.evaluation.ops import pearson, quantile_group_ids, rank_ic, summarize_ic
from core.factor.experiment import evaluation_upstream, upstream_data_version
from core.factor.ledger import append_ledger, count_trials

_FACTOR_ID = re.compile(r"[a-z][a-z0-9_]*\Z")


def _parse_date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip().replace("-", "")
    return datetime.strptime(text, "%Y%m%d").date()


def _validate_frame(frame: pd.DataFrame, factor_id: str) -> pd.DataFrame:
    if not isinstance(frame, pd.DataFrame):
        raise TypeError("quick_eval expects a pandas DataFrame")
    if not _FACTOR_ID.fullmatch(factor_id):
        raise ValueError(f"Invalid factor_id: {factor_id!r}")
    missing = [column for column in ("trade_date", "ts_code", "value") if column not in frame]
    if missing:
        raise ValueError(f"Factor frame missing columns: {missing}")
    if frame.empty:
        raise ValueError("Factor frame is empty")
    cleaned = frame[["trade_date", "ts_code", "value"]].copy(deep=True)
    cleaned["trade_date"] = pd.to_datetime(cleaned["trade_date"], errors="raise").dt.date
    if cleaned["trade_date"].isna().any():
        raise ValueError("Factor frame contains missing trade_date")
    if cleaned["ts_code"].isna().any() or cleaned["ts_code"].astype(str).str.strip().eq("").any():
        raise ValueError("Factor frame contains missing ts_code")
    cleaned["ts_code"] = cleaned["ts_code"].astype(str)
    cleaned["value"] = pd.to_numeric(cleaned["value"], errors="raise").astype("float64")
    if not np.isfinite(cleaned["value"].to_numpy()).all():
        raise ValueError("Factor frame contains missing or non-finite values")
    if cleaned.duplicated(["trade_date", "ts_code"]).any():
        raise ValueError("Factor frame contains duplicate trade_date/ts_code keys")
    return cleaned


def _frame_fingerprint(frame: pd.DataFrame) -> str:
    ordered = frame.sort_values(["trade_date", "ts_code"], kind="mergesort")
    digest = hashlib.sha256()
    for day, code, val in zip(ordered["trade_date"], ordered["ts_code"], ordered["value"]):
        digest.update(f"{day.isoformat()}|{code}|{val:.16g}\n".encode("utf-8"))
    return digest.hexdigest()


def quick_eval(
    frame: pd.DataFrame,
    factor_id: str = "quick_factor",
    *,
    horizons=(5, 20),
    expected_direction: int = 1,
    universe_id: str | None = None,
    profile: str | None = None,
    store=None,
    config_root=None,
    ledger_path=None,
    params: dict | None = None,
) -> dict:
    """Evaluate a raw factor DataFrame in memory on the in-sample window only."""
    cleaned = _validate_frame(frame, factor_id)
    if expected_direction not in (-1, 0, 1):
        raise ValueError("expected_direction must be -1, 0 or 1")
    direction = 1 if expected_direction == 0 else expected_direction

    research = load_settings("factor_research.yaml", config_root)
    allowed_horizons = set(research["labels"]["horizons"])
    horizon_list = [int(h) for h in horizons]
    unsupported = sorted(set(horizon_list) - allowed_horizons)
    if not horizon_list or unsupported:
        raise ValueError(f"Unsupported horizons: {unsupported or horizon_list}")

    in_sample_end = _parse_date(research["sample"]["in_sample_end"])
    in_sample = cleaned[cleaned["trade_date"] <= in_sample_end].copy()
    if in_sample.empty:
        raise ValueError(f"Factor frame has no rows inside the in-sample window (<= {in_sample_end})")

    selected_universe = universe_id or research["composition"]["universe_id"]
    annualization_days = int(research["evaluation"]["annualization_days"])
    min_cs = int(research["sample"]["min_cross_section_count"])
    cutoff_sql = date_sql(qs(in_sample_end.isoformat()))
    min_day = min(in_sample["trade_date"])
    max_day = max(in_sample["trade_date"])
    start_sql = date_sql(qs(min_day.isoformat()))
    end_sql = date_sql(qs(max_day.isoformat()))
    label_ids = ", ".join(qs(f"ret_o2o_{h}") for h in horizon_list)

    ctx = nullcontext(store) if store is not None else Store(
        load_paths(profile=profile), config_root=config_root, stage="stage2")
    with ctx as active_store:
        upstream = evaluation_upstream(active_store.paths, tables=[
            ("l2", "daily_research_universe"), ("l3", "forward_return")])
        data_version = upstream_data_version(upstream)
        universe_rel = active_store.output_relation("l2", "daily_research_universe")
        label_rel = active_store.output_relation("l3", "forward_return")
        members_df = active_store.db.execute(f"""
            SELECT trade_date, ts_code
            FROM {universe_rel}
            WHERE universe_id = {qs(selected_universe)}
              AND is_in_universe IS TRUE
              AND trade_date >= {start_sql}
              AND trade_date <= {end_sql}
              AND trade_date <= {cutoff_sql}
        """).df()
        labels_df = active_store.db.execute(f"""
            SELECT trade_date, ts_code, label_id, ret
            FROM {label_rel}
            WHERE label_id IN ({label_ids})
              AND trade_date >= {start_sql}
              AND trade_date <= {end_sql}
              AND trade_date <= {cutoff_sql}
        """).df()

    if not members_df.empty:
        members_df["trade_date"] = pd.to_datetime(members_df["trade_date"]).dt.date
        universe_panel = in_sample.merge(members_df, on=["trade_date", "ts_code"], how="inner")
    else:
        universe_panel = in_sample.iloc[0:0].copy()

    if not labels_df.empty:
        labels_df["trade_date"] = pd.to_datetime(labels_df["trade_date"]).dt.date

    horizon_results = {}
    for h in horizon_list:
        label_id = f"ret_o2o_{h}"
        if labels_df.empty:
            merged = universe_panel.iloc[0:0].copy()
        else:
            sub_labels = labels_df[labels_df["label_id"] == label_id][["trade_date", "ts_code", "ret"]]
            merged = universe_panel.merge(sub_labels, on=["trade_date", "ts_code"], how="inner")
            merged = merged[merged["ret"].notna() & np.isfinite(merged["ret"].to_numpy())].sort_values(
                ["trade_date", "ts_code"], kind="mergesort")

        daily_ics, daily_rank_ics = [], []
        group_returns_by_count: dict[int, dict[int, list[float]]] = {}
        days_by_count: dict[int, int] = {}

        for _, group in merged.groupby("trade_date", sort=True):
            x = group["value"].to_numpy(dtype=np.float64)
            y = group["ret"].to_numpy(dtype=np.float64)
            n = len(x)
            g_count = _group_count(n, "full", research)
            if n < min_cs or g_count == 0:
                continue
            daily_ics.append(pearson(x, y))
            daily_rank_ics.append(rank_ic(x, y))
            g_ids = quantile_group_ids(x, direction, g_count)
            bucket = group_returns_by_count.setdefault(g_count, {g: [] for g in range(1, g_count + 1)})
            days_by_count[g_count] = days_by_count.get(g_count, 0) + 1
            for g in range(1, g_count + 1):
                mask = g_ids == g
                if np.any(mask):
                    bucket[g].append(float(np.mean(y[mask])))

        stats = summarize_ic(daily_ics, daily_rank_ics, h, annualization_days)
        if days_by_count:
            chosen_count = max(days_by_count, key=lambda c: (days_by_count[c], c))
            bucket = group_returns_by_count[chosen_count]
            group_means = [float(np.mean(bucket[g])) if bucket[g] else None
                           for g in range(1, chosen_count + 1)]
        else:
            chosen_count = 0
            group_means = []

        ls_mean = (
            float(group_means[0] - group_means[-1])
            if len(group_means) >= 2 and group_means[0] is not None and group_means[-1] is not None
            else None
        )
        horizon_results[h] = {
            "horizon": h,
            "label_id": label_id,
            "n_days": stats["rank_ic"]["n_days"],
            "ic_mean": stats["ic"]["mean"],
            "ic_std": stats["ic"]["std"],
            "rank_ic_mean": stats["rank_ic"]["mean"],
            "rank_ic_std": stats["rank_ic"]["std"],
            "rank_icir": stats["rank_icir"],
            "annualized_rank_icir": stats["annualized_rank_icir"],
            "nw_t": stats["rank_ic_t_stat"],
            "group_count": chosen_count,
            "group_mean_returns": group_means,
            "long_short_mean_period_return": ls_mean,
        }

    ledger_params = dict(params or {})
    ledger_params.setdefault("frame_sha256", _frame_fingerprint(in_sample))
    ledger_params.setdefault("rows_used", int(len(in_sample)))
    ledger_metrics = {}
    for h in (5, 20):
        if h in horizon_results:
            ledger_metrics[f"h{h}_rank_ic"] = horizon_results[h]["rank_ic_mean"]
            ledger_metrics[f"h{h}_nw_t"] = horizon_results[h]["nw_t"]

    append_ledger(
        ledger_path,
        factor_id=factor_id,
        source="quick_eval",
        params=ledger_params,
        universe=selected_universe,
        data_version=data_version,
        metrics=ledger_metrics,
    )
    trials = count_trials(ledger_path, factor_id)

    return {
        "factor_id": factor_id,
        "universe_id": selected_universe,
        "data_version": data_version,
        "rows_used": int(len(in_sample)),
        "sample": {
            "start": min_day.isoformat(),
            "end": max_day.isoformat(),
            "in_sample_end": in_sample_end.isoformat(),
            "out_of_sample_read": False,
        },
        "horizons": horizon_results,
        "trial_count": trials,
    }
