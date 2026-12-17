"""Small pandas-first API for custom factor research."""
import re

import numpy as np
import pandas as pd

from core.data.store import date_sql, qi, qs
from core.factor.registry import make_spec
from core.market.prices import date_window

_FACTOR_ID = re.compile(r"[a-z][a-z0-9_]*\Z")


def relation_frame(store, relation: str) -> pd.DataFrame:
    """Materialize any readable DuckDB relation as a pandas DataFrame."""
    return store.db.execute(f"SELECT * FROM {relation}").df()


def output_frame(store, layer: str, name: str, *, columns=None, start=None,
                 end=None, input_end=None) -> pd.DataFrame:
    """Read a published output into pandas without requiring factor SQL.

    start/end select input dates; input_end is an additional hard data cutoff.
    For rolling factors, leave start=None while loading history and apply the
    requested output start through factor_result() after calculation.
    """
    relation = store.output_relation(layer, name)
    selected = "*" if columns is None else ", ".join(qi(column) for column in columns)
    conditions = []
    if start is not None or end is not None:
        conditions.append(date_window(store, start, end, "trade_date"))
    if input_end is not None:
        conditions.append(f"trade_date<={date_sql(qs(input_end))}")
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    return relation_frame(store, f"(SELECT {selected} FROM {relation}{where})")


def factor_result(store, frame: pd.DataFrame, factor_id: str, *, start=None,
                  end=None) -> str:
    """Validate pandas factor values and return a DuckDB temporary view name.

    The input must contain trade_date, ts_code and value. Missing/non-finite
    values and duplicate stock-date keys are rejected rather than silently
    filled or dropped. Any additional columns are intentionally excluded.
    """
    if not isinstance(frame, pd.DataFrame):
        raise TypeError("factor_result expects a pandas DataFrame")
    if not _FACTOR_ID.fullmatch(factor_id):
        raise ValueError(f"Invalid factor_id: {factor_id!r}")
    missing = [column for column in ("trade_date", "ts_code", "value") if column not in frame]
    if missing:
        raise ValueError(f"Factor result missing columns: {missing}")
    if frame.empty:
        raise ValueError("Factor result is empty")

    result = frame.copy(deep=True)
    if "factor_id" in result:
        if result["factor_id"].isna().any() or not result["factor_id"].eq(factor_id).all():
            raise ValueError("Factor result factor_id does not match compute() SPEC")
    result["trade_date"] = pd.to_datetime(result["trade_date"], errors="raise").dt.date
    if result["trade_date"].isna().any():
        raise ValueError("Factor result contains missing trade_date")
    if result["ts_code"].isna().any() or result["ts_code"].astype(str).str.strip().eq("").any():
        raise ValueError("Factor result contains missing ts_code")
    result["ts_code"] = result["ts_code"].astype(str)
    result["factor_id"] = factor_id
    result["value"] = pd.to_numeric(result["value"], errors="raise").astype("float64")
    if not np.isfinite(result["value"].to_numpy()).all():
        raise ValueError("Factor result contains missing or non-finite values")
    if result.duplicated(["trade_date", "ts_code"]).any():
        raise ValueError("Factor result contains duplicate trade_date/ts_code keys")

    stem = "factor_pandas_" + factor_id
    table = qi(stem)
    registration = stem + "_input"
    view = qi("factor_plugin_" + factor_id)
    registered = False
    try:
        store.db.register(registration, result[["trade_date", "ts_code", "factor_id", "value"]])
        registered = True
        store.db.execute(f"""CREATE OR REPLACE TEMP TABLE {table} AS
            SELECT trade_date::DATE AS trade_date, ts_code::VARCHAR AS ts_code,
                   factor_id::VARCHAR AS factor_id, value::DOUBLE AS value
            FROM {qi(registration)}""")
    finally:
        if registered:
            store.db.unregister(registration)
    window = date_window(store, start, end, "trade_date") if start is not None or end is not None else "TRUE"
    store.db.execute(f"""CREATE OR REPLACE TEMP VIEW {view} AS
        SELECT trade_date, ts_code, factor_id, value FROM {table} WHERE {window}""")
    return "factor_plugin_" + factor_id


def quick_eval(frame: pd.DataFrame, factor_id: str = "quick_factor", **kwargs) -> dict:
    """In-memory in-sample evaluation of a factor frame; see core.evaluation.quick.

    Call it from notebooks or scripts, never from compute(): factor calculation must
    not see labels. Appends one source=quick_eval row to the global trial ledger.
    """
    from core.evaluation.quick import quick_eval as _quick_eval
    return _quick_eval(frame, factor_id, **kwargs)


__all__ = ["factor_result", "make_spec", "output_frame", "quick_eval", "relation_frame"]
