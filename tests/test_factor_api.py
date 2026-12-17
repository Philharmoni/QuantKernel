"""Public pandas-first factor API and canonical SPEC metadata."""
import pandas as pd
import pytest

from core.calendar import build_calendar
from core.config import Paths
from core.config.paths import PROJECT_ROOT
from core.data.store import Store
from core.factor.api import factor_result, make_spec, output_frame, relation_frame
from core.factor.compute import momentum_factor
from core.factor.plugin import load_factor_compute
from core.factor.registry import factor_registry_block, normalize_factor_spec
from core.market.prices import build_adjusted_price


def test_make_spec_supplies_technical_defaults_without_unit():
    inputs = {"table": "daily_adjusted_price", "fields": ["total_mv"]}
    spec = make_spec(factor_id="toy_factor", category="size",
                     description="custom pandas calculation", direction=-1, inputs=inputs)
    assert spec["version"] == 1
    assert spec["valid_from"] == "20180601"
    assert spec["expected_direction"] == -1
    assert spec["description"] == "custom pandas calculation"
    assert "formula" not in spec and "unit" not in spec
    assert spec["inputs"] == inputs and spec["inputs"] is not inputs
    with pytest.raises(ValueError, match="description"):
        make_spec(factor_id="toy_factor", category="size", description="")
    with pytest.raises(ValueError, match="expected_direction"):
        make_spec(factor_id="toy_factor", category="size", description="x", direction=2)


def test_canonical_spec_preserves_extensions_and_rejects_legacy_fields():
    spec = make_spec(factor_id="mom_test", category="momentum", description="momentum",
                     lookback=20, min_periods=20, skip_recent=2)
    assert normalize_factor_spec(spec)["skip_recent"] == 2
    assert "description:" in factor_registry_block(spec)
    for field in ("formula", "unit"):
        with pytest.raises(ValueError, match="Legacy"):
            normalize_factor_spec({**spec, field: "legacy"})


def test_pandas_factor_result_and_output_frame_round_trip(tmp_path):
    raw = PROJECT_ROOT / "tests" / "fixtures" / "golden_stage2"
    with Store(Paths(raw, tmp_path / "middle")) as store:
        frame = pd.DataFrame({
            "trade_date": pd.to_datetime(["2020-01-02", "2020-01-03"]),
            "ts_code": ["SA001.SZ", "SA002.SZ"],
            "value": [1, 2.5],
        })
        relation = factor_result(store, frame, "toy_factor")
        rows = store.rows(f"SELECT * FROM {relation} ORDER BY trade_date")
        assert [str(row["trade_date"]) for row in rows] == ["2020-01-02", "2020-01-03"]
        assert [row["value"] for row in rows] == [1.0, 2.5]
        assert {row["factor_id"] for row in rows} == {"toy_factor"}
        assert relation_frame(store, relation).shape == (2, 4)

        store.publish("l1", "toy_input", f"SELECT * FROM {relation}",
                      ["trade_date", "ts_code", "factor_id"])
        loaded = output_frame(store, "l1", "toy_input",
                              columns=["trade_date", "ts_code", "value"], input_end="20200102")
        assert loaded.to_dict("records") == [{"trade_date": pd.Timestamp("2020-01-02"),
                                              "ts_code": "SA001.SZ", "value": 1.0}]

        replacement = frame.iloc[[0]].copy()
        replacement["value"] = 3.0
        relation = factor_result(store, replacement, "toy_factor")
        assert store.rows(f"SELECT value FROM {relation}") == [{"value": 3.0}]

        duplicate = pd.concat([frame, frame.iloc[[0]]], ignore_index=True)
        with pytest.raises(ValueError, match="duplicate"):
            factor_result(store, duplicate, "toy_factor")
        invalid = frame.copy()
        invalid.loc[0, "value"] = float("nan")
        with pytest.raises(ValueError, match="non-finite"):
            factor_result(store, invalid, "toy_factor")


def test_pandas_example_matches_existing_momentum_and_truncates(tmp_path):
    raw = PROJECT_ROOT / "tests" / "fixtures" / "golden_stage2"
    with Store(Paths(raw, tmp_path / "middle")) as store:
        build_calendar(store)
        build_adjusted_price(store)
        module = load_factor_compute("example_mom_20")
        actual = module.compute(store, start="20200323", end="20200331")
        expected = momentum_factor(store, "expected_mom", 20,
                                   start="20200323", end="20200331")
        actual_rows = store.rows(f"SELECT trade_date,ts_code,value FROM {actual} ORDER BY 1,2")
        expected_rows = store.rows(f"SELECT trade_date,ts_code,value FROM {expected} ORDER BY 1,2")
        assert [(row["trade_date"], row["ts_code"]) for row in actual_rows] == [
            (row["trade_date"], row["ts_code"]) for row in expected_rows]
        assert [row["value"] for row in actual_rows] == pytest.approx(
            [row["value"] for row in expected_rows])

        truncated = module.compute(store, start="20200331", end="20200331", input_end="20200331")
        truncated_rows = store.rows(f"SELECT trade_date,ts_code,value FROM {truncated} ORDER BY 1,2")
        expected_end = [row for row in expected_rows if str(row["trade_date"]) == "2020-03-31"]
        assert [(row["trade_date"], row["ts_code"]) for row in truncated_rows] == [
            (row["trade_date"], row["ts_code"]) for row in expected_end]
        assert [row["value"] for row in truncated_rows] == pytest.approx(
            [row["value"] for row in expected_end])
