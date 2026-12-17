"""Step 5 baseline factor library: every registered factor's golden value (or
required absence) in tests/fixtures/golden_stage2/expected.json's "factors"
section, plus unit conversion, valid_from, key uniqueness and the full-date
truncation-invariance gate.
"""
from datetime import datetime
import json
import math
import shutil

import pytest
import yaml

from core.calendar import build_calendar
from core.calendar.trading import TradingCalendar
from core.config import Paths
from core.config.paths import PROJECT_ROOT
from core.data.store import Store, qs
from core.factor.baseline import build_factor_values
from core.factor.entry import check_factor_label_isolation, check_no_raw_access
from core.factor.registry import load_factor_registry
from core.factor.report import build_factor_coverage_report, build_vendor_comparison
from core.factor.truncate import check_truncation_invariance
from core.financial.available import build_financial_available
from core.financial.quarters import build_quarterly_and_ttm
from core.market.prices import build_adjusted_price
from core.market.state import build_stock_state
from core.market.trading import build_trade_status

ALL_FACTOR_IDS = ["log_total_mv", "log_circ_mv", "ep_ttm", "sp_ttm", "cfp_ttm", "bp",
                  "mom_12_1", "mom_6_1", "rev_20", "vol_20", "vol_60", "turn_20",
                  "amihud_20", "log_amount_20", "rev_yoy_q", "np_yoy_q", "roa_ttm", "roe_ttm"]
COMPOSITE_FACTOR_IDS = ["composite_equal", "composite_icir_60"]
# v2: yoy uses abs(base) and ROE/ROA require a positive denominator.
FORMULA_V2_FACTOR_IDS = {"rev_yoy_q", "np_yoy_q", "roa_ttm", "roe_ttm"}


def _parse(value):
    return datetime.strptime(value, "%Y%m%d").date()


@pytest.fixture
def expected(golden_stage2_root):
    return json.loads((golden_stage2_root / "expected.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module", params=["stage1", "stage2"])
def built_store(tmp_path_factory, request):
    golden_stage2_root = PROJECT_ROOT / "tests" / "fixtures" / "golden_stage2"
    tmp_path = tmp_path_factory.mktemp("factor_baseline")
    destination = tmp_path / "configs"
    destination.mkdir()
    for filename in ("tushare_tables.yaml", "data_middle_layer.yaml"):
        shutil.copy2(PROJECT_ROOT / "configs" / filename, destination / filename)
    path = destination / "data_middle_layer.yaml"
    rules = yaml.safe_load(path.read_text(encoding="utf-8"))
    rules["trade_status"].update(
        limit_events_complete=True,
        suspension_events_complete=True,
        suspension_complete_code_suffixes=["SH", "SZ", "BJ"],
        coverage_start="20200302", coverage_end="20200605",
        limit_coverage_start="20200302", limit_coverage_end="20200605",
    )
    path.write_text(yaml.safe_dump(rules, allow_unicode=True), encoding="utf-8")
    with Store(Paths(golden_stage2_root, tmp_path / "middle"), config_root=destination,
               stage=request.param) as store:
        build_calendar(store)
        build_adjusted_price(store)
        build_stock_state(store)
        build_trade_status(store)
        build_financial_available(store)
        build_quarterly_and_ttm(store)
        build_factor_values(store)
        yield store


def _value(store, ts_code, trade_date, factor_id):
    if len(trade_date) == 8 and "-" not in trade_date:
        trade_date = _parse(trade_date).isoformat()
    relation = store.output_relation("l3", "factor_value")
    rows = store.rows(f"SELECT value FROM {relation} WHERE ts_code={qs(ts_code)} "
                      f"AND trade_date=DATE {qs(trade_date)} AND factor_id={qs(factor_id)}")
    assert len(rows) <= 1, (ts_code, trade_date, factor_id, rows)
    return rows[0]["value"] if rows else None


def test_registry_has_all_baseline_factors_with_complete_metadata():
    raw = yaml.safe_load((PROJECT_ROOT / "configs" / "factor_registry.yaml").read_text(encoding="utf-8"))
    assert "factors" not in raw and "registry_version" not in raw
    assert list(raw) == ALL_FACTOR_IDS + COMPOSITE_FACTOR_IDS
    registry = load_factor_registry()
    ids = [f["factor_id"] for f in registry["factors"]]
    assert ids == ALL_FACTOR_IDS + COMPOSITE_FACTOR_IDS
    for factor in registry["factors"]:
        assert factor["version"] == (2 if factor["factor_id"] in FORMULA_V2_FACTOR_IDS else 1)
        assert factor["valid_from"] == "20180601"
        assert isinstance(factor["description"], str) and factor["description"]
        assert "formula" not in factor and "unit" not in factor
        assert factor["category"] in ("size", "value", "momentum", "volatility", "liquidity",
                                      "growth", "quality", "composite")


def test_golden_factor_values_and_required_absences(built_store, expected):
    cases = expected["factors"]
    for name, case in cases.items():
        if not isinstance(case, dict) or "trade_date" not in case:
            continue
        ts_code = name.split("_at_")[0] + ".SZ"
        for factor_id, wanted in case.get("values", {}).items():
            actual = _value(built_store, ts_code, case["trade_date"], factor_id)
            assert actual is not None, (name, factor_id, "missing row")
            assert actual == pytest.approx(wanted, rel=1e-9, abs=1e-15), (name, factor_id, actual, wanted)
        for factor_id in case.get("absent", []):
            assert _value(built_store, ts_code, case["trade_date"], factor_id) is None, (name, factor_id)


def test_market_cap_unit_conversion_is_yuan(built_store):
    # total_mv = 100 * 10000 = 1,000,000 万元; log factor must use 元 (x10000),
    # i.e. ln(1e10), not ln(1e6). Guards the 万元->元 conversion explicitly.
    assert _value(built_store, "SA001.SZ", "20200323", "log_total_mv") == pytest.approx(math.log(1e10))
    assert _value(built_store, "SA001.SZ", "20200323", "log_amount_20") is None
    assert _value(built_store, "SA001.SZ", "20200330", "log_amount_20") == pytest.approx(math.log(1e7))


def test_factor_key_uniqueness_and_valid_from(built_store):
    relation = built_store.output_relation("l3", "factor_value")
    duplicates = built_store.rows(f"""SELECT trade_date, ts_code, factor_id, count(*) AS n
        FROM {relation} GROUP BY 1,2,3 HAVING count(*)>1 LIMIT 5""")
    assert duplicates == []
    early = built_store.rows(f"SELECT count(*) AS n FROM {relation} WHERE trade_date<DATE '2018-06-01'")
    assert early[0]["n"] == 0
    ids = {r["factor_id"] for r in built_store.rows(f"SELECT DISTINCT factor_id FROM {relation}")}
    # mom_12_1/mom_6_1 can never be computed on a 66-day fixture; all other 16
    # factors must appear somewhere.
    assert ids == set(ALL_FACTOR_IDS) - {"mom_12_1", "mom_6_1"}


def test_rolling_windows_do_not_compress_suspensions(built_store, expected):
    # Explicitly asserted again here (also covered by the golden table): SA003's
    # two suspended days inside the window must reduce the observation count.
    case = expected["factors"]["SA003_at_index35_absent"]
    for factor_id in case["absent"]:
        assert _value(built_store, "SA003.SZ", case["trade_date"], factor_id) is None
    # index60's window (index41..60) excludes both SA003 suspensions (index16
    # and index35), so its 20-day turnover mean exists again.
    calendar = TradingCalendar.from_store(built_store)
    late_date = calendar.trade_dates[60].isoformat()
    assert _value(built_store, "SA003.SZ", late_date, "turn_20") == pytest.approx(2.0)


def test_truncation_invariance_on_every_fixture_date(built_store):
    calendar = TradingCalendar.from_store(built_store)
    report = check_truncation_invariance(built_store, calendar.trade_dates, factor_ids=ALL_FACTOR_IDS)
    assert report["compared_values"] > 0
    assert report["mismatches"] == [], report["mismatches"][:5]
    assert report["passed"] is True
    compact = check_truncation_invariance(
        built_store, [calendar.trade_dates[-1].strftime("%Y%m%d")], factor_ids=["rev_20"])
    assert compact["passed"] and compact["compared_values"] > 0


def test_coverage_and_vendor_reports_on_fixture(built_store):
    coverage = build_factor_coverage_report(built_store)
    assert {row["factor_id"] for row in coverage["summary"]} == set(ALL_FACTOR_IDS + COMPOSITE_FACTOR_IDS)
    daily_path = built_store.paths.output("l3", "factor_value", "coverage_daily.parquet")
    assert daily_path.is_file()
    vendor = build_vendor_comparison(built_store)
    ep = vendor["comparisons"]["ep_ttm"]
    bp = vendor["comparisons"]["bp"]
    assert ep["n"] > 0 and bp["n"] > 0
    # SA001's ep_ttm=0.05 vs vendor 0.04 -> 25% relative deviation, deliberately
    # above the 5% large-deviation threshold; bp matches its vendor reciprocal.
    assert ep["large_deviation_count"] > 0
    assert bp["median_abs_rel_dev"] == pytest.approx(0.0, abs=1e-12)


def test_factor_module_isolation_guards():
    assert check_no_raw_access() == []
    assert check_factor_label_isolation() == []


@pytest.fixture
def formula_store(monkeypatch):
    import duckdb
    from types import SimpleNamespace
    from core.factor import compute

    db = duckdb.connect()
    db.execute("""CREATE TABLE v_quarterly AS SELECT * FROM (VALUES
        (DATE '2020-05-06', 'NEG', DATE '2020-03-31', 'available', -50.0),
        (DATE '2020-05-06', 'NEG', DATE '2019-03-31', 'available', -100.0),
        (DATE '2020-05-06', 'WORSE', DATE '2020-03-31', 'available', -150.0),
        (DATE '2020-05-06', 'WORSE', DATE '2019-03-31', 'available', -100.0),
        (DATE '2020-05-06', 'POS', DATE '2020-03-31', 'available', 120.0),
        (DATE '2020-05-06', 'POS', DATE '2019-03-31', 'available', 100.0),
        (DATE '2020-05-06', 'ZERO', DATE '2020-03-31', 'available', 10.0),
        (DATE '2020-05-06', 'ZERO', DATE '2019-03-31', 'available', 0.0)
    ) t(trade_date, ts_code, end_date, status, value)""")
    db.execute("""CREATE TABLE v_ttm AS SELECT * FROM (VALUES
        (DATE '2020-05-06', 'POSEQ', DATE '2020-03-31', 'available', 10.0),
        (DATE '2020-05-06', 'NEGEQ', DATE '2020-03-31', 'available', 10.0),
        (DATE '2020-05-06', 'ZEROEQ', DATE '2020-03-31', 'available', 10.0)
    ) t(trade_date, ts_code, end_date, status, value)""")
    db.execute("""CREATE TABLE v_balance AS SELECT * FROM (VALUES
        (DATE '2020-05-06', 'POSEQ', 100.0, 200.0),
        (DATE '2020-05-06', 'NEGEQ', -100.0, -200.0),
        (DATE '2020-05-06', 'ZEROEQ', 0.0, 0.0)
    ) t(trade_date, ts_code, total_hldr_eqy_exc_min_int, total_assets)""")

    def versions(store, view, table, metric, input_end=None, start=None, end=None):
        source = "v_quarterly" if table == "quarterly_financial" else "v_ttm"
        db.execute(f"CREATE OR REPLACE TEMP VIEW {view} AS SELECT * FROM {source}")

    def current(store, view, source_view):
        db.execute(f"""CREATE OR REPLACE TEMP VIEW {view} AS SELECT * FROM {source_view}
                       QUALIFY end_date = max(end_date) OVER (PARTITION BY trade_date, ts_code)""")

    def balance(store, view, input_end=None, start=None, end=None):
        db.execute(f"CREATE OR REPLACE TEMP VIEW {view}_current AS SELECT * FROM v_balance")

    monkeypatch.setattr(compute, "metric_versions_daily", versions)
    monkeypatch.setattr(compute, "current_metric_daily", current)
    monkeypatch.setattr(compute, "balance_versions_daily", balance)
    yield SimpleNamespace(db=db)
    db.close()


def _factor_values(store, view):
    return {row[0]: row[1] for row in store.db.execute(f"SELECT ts_code, value FROM {view}").fetchall()}


def test_quarterly_yoy_uses_absolute_base_and_skips_zero_base(formula_store):
    from core.factor.compute import quarterly_yoy_factor
    view = quarterly_yoy_factor(formula_store, "np_yoy_q", "n_income_attr_p")
    values = _factor_values(formula_store, view)
    assert values["POS"] == pytest.approx(0.2)
    assert values["NEG"] == pytest.approx(0.5)      # loss narrowed: improvement must be positive
    assert values["WORSE"] == pytest.approx(-0.5)   # loss widened: negative
    assert "ZERO" not in values


def test_ttm_balance_factor_requires_positive_denominator(formula_store):
    from core.factor.compute import ttm_balance_factor
    for field in ("total_hldr_eqy_exc_min_int", "total_assets"):
        view = ttm_balance_factor(formula_store, "x", field)
        values = _factor_values(formula_store, view)
        assert set(values) == {"POSEQ"}
        assert values["POSEQ"] > 0


def test_coverage_denominator_is_limited_to_the_experiment_interval(built_store):
    full = build_factor_coverage_report(built_store, factor_ids=["log_total_mv"])
    window = build_factor_coverage_report(built_store, factor_ids=["log_total_mv"],
                                          start="20200406", end="20200430")
    calendar = TradingCalendar.from_store(built_store)
    days = [d for d in calendar.trade_dates if datetime(2020, 4, 6).date() <= d <= datetime(2020, 4, 30).date()]
    assert window["summary"][0]["days"] <= len(days) < full["summary"][0]["days"]
    assert window["summary"][0]["days"] > 0


def test_merge_existing_replaces_only_selected_factors(built_store):
    def snapshot():
        relation = built_store.output_relation("l3", "factor_value")
        return {row["factor_id"]: (row["n"], row["total"]) for row in built_store.rows(
            f"SELECT factor_id, count(*) AS n, sum(value) AS total FROM {relation} GROUP BY 1")}
    before = snapshot()
    build_factor_values(built_store, factor_ids=["bp", "log_total_mv"], merge_existing=True)
    after = snapshot()
    assert set(after) == set(before) and len(before) > 2
    for factor_id, expected in before.items():
        assert after[factor_id] == pytest.approx(expected), factor_id
    with pytest.raises(ValueError, match="explicit factor_ids"):
        build_factor_values(built_store, merge_existing=True)
