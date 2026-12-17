"""Step 7 evaluation formulas, panel products, repeatability and OOS locking."""
from datetime import date, timedelta
import json
import math
import shutil

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest
import yaml

from core.config import Paths
from core.config.paths import PROJECT_ROOT
from core.data.store import Store
from core.evaluation.builder import _add_quantile_summary, evaluate_factors
from core.evaluation.ops import (average_rank, newey_west_t, one_way_turnover,
                                 performance_metrics, quantile_group_ids,
                                 rank_ic, summarize_ic)
from core.evaluation.trial import append_trial_log, read_trial_log


@pytest.fixture
def expected(golden_stage2_root):
    return json.loads((golden_stage2_root / "expected.json").read_text(encoding="utf-8"))


def test_ic_and_rank_ic_match_handwritten_tie_fixture(expected):
    case = expected["evaluation_formula_fixture"]["ic_rank_ic_with_ties"]
    pairs = [value for value in case["raw_pairs_8_stocks"].values() if value["ret5"] is not None]
    factors = [value["factor"] for value in pairs]
    returns = [value["ret5"] for value in pairs]
    assert len(pairs) == case["valid_pairs_n"]
    from core.evaluation.ops import pearson
    assert pearson(factors, returns) == pytest.approx(case["pearson_ic"], abs=1e-15)
    assert rank_ic(factors, returns) == case["spearman_rank_ic"]
    factor_ranks = average_rank(factors)
    return_ranks = average_rank(returns)
    expected_factor_ranks = case["average_rank_of_factor_among_valid_7"]
    expected_return_ranks = case["average_rank_of_ret5_among_valid_7"]
    valid_codes = [code for code, value in case["raw_pairs_8_stocks"].items() if value["ret5"] is not None]
    for code, factor_rank, return_rank in zip(valid_codes, factor_ranks, return_ranks):
        assert factor_rank == expected_factor_ranks[code]
        assert return_rank == expected_return_ranks[code]


def test_newey_west_and_ic_summary_match_closed_forms(expected):
    case = expected["evaluation_formula_fixture"]["newey_west_t_closed_form"]
    assert newey_west_t(case["series"], case["horizon"]) == pytest.approx(case["expected_t"])
    assert newey_west_t([1, 2, 3, 4], 1) == pytest.approx(2.5 / (math.sqrt(5 / 3) / 2))
    assert newey_west_t([1, 1, 1], 5) is None
    # lag is 2h: closed form with L=4 and weights 1-lag/5
    centered = [-1.5, -0.5, 0.5, 1.5]
    gammas = [sum(centered[i] * centered[i - lag] for i in range(lag, 4)) / 4 for lag in range(1, 5)]
    lrv = 1.25 + 2 * sum((1 - lag / 5) * gamma for lag, gamma in zip(range(1, 5), gammas))
    assert lrv == pytest.approx(case["long_run_variance"])
    assert newey_west_t([1, 2, 3, 4], 2) == pytest.approx(2.5 / math.sqrt(lrv / 4))
    result = summarize_ic([0.1, -0.2, 0.3], [0.2, 0.0, -0.2], 5, 252)
    assert result["ic"]["mean"] == pytest.approx(1 / 15)
    assert result["ic"]["std"] == pytest.approx(math.sqrt(19 / 450))
    assert result["ic"]["win_rate"] == pytest.approx(2 / 3)
    assert result["rank_ic"]["mean"] == 0.0
    assert result["rank_icir"] == 0.0 and result["rank_ic_t_stat"] == 0.0


def test_annualized_rank_icir_shares_newey_west_variance():
    ranks = [0.05, 0.10, -0.02, 0.07, 0.03, 0.12, -0.04, 0.06, 0.01, 0.09, 0.04, 0.02]
    for horizon in (1, 5, 20):
        result = summarize_ic(ranks, ranks, horizon, 252)
        t_stat = newey_west_t(ranks, horizon)
        assert result["rank_ic_t_stat"] == pytest.approx(t_stat)
        assert result["annualized_rank_icir"] == pytest.approx(t_stat / math.sqrt(len(ranks) / 252))
    # h=1 equals the plain daily ICIR scaled by sqrt(252) up to the ddof difference
    plain = summarize_ic(ranks, ranks, 1, 252)
    assert plain["annualized_rank_icir"] == pytest.approx(
        plain["rank_icir"] * math.sqrt(252) * math.sqrt((len(ranks) - 1) / len(ranks)))
    assert summarize_ic([], [], 5, 252)["annualized_rank_icir"] is None


def test_group_performance_matches_handwritten_fixture(expected):
    case = expected["evaluation_formula_fixture"]["group_performance_standalone_series"]
    dates = [date(2020, 1, 2) + timedelta(days=20 * i) for i in range(4)]
    for prefix in ("group1", "long_short"):
        actual = performance_metrics(case[f"{prefix}_returns"], dates, case["periods_per_year"])
        for metric, value in case[prefix].items():
            if metric in ("wealth_path", "drawdown_path"):
                continue
            assert actual[metric] == pytest.approx(value, abs=1e-14), (prefix, metric)
        assert actual["n_periods"] == 4
    assert actual["max_drawdown_start"] == "2020-01-02"
    assert actual["max_drawdown_end"] == "2020-03-02"


def test_quantile_direction_ties_and_turnover():
    # Expected direction +1: largest values form group 1. Ties receive average
    # ranks and therefore cannot cross a quantile edge inconsistently.
    groups = quantile_group_ids([1, 2, 2, 4], 1, 2)
    assert groups.tolist() == [2, 2, 2, 1]
    assert quantile_group_ids([1, 2, 2, 4], -1, 2).tolist() == [1, 1, 1, 2]
    assert one_way_turnover([], ["A"]) is None
    assert one_way_turnover(["A", "B"], ["B", "C"]) == pytest.approx(0.5)


def test_breakeven_cost_and_monotonicity_closed_form():
    row = {"label_id": "ret_o2o_5"}
    offset_rows = [{"rebalance_offset": 0, "dates": [date(2020, 1, 2), date(2020, 1, 28)],
                    "long_returns": [0.10, 0.20], "short_returns": [0.02, 0.04],
                    "long_turnovers": [None, 0.5], "short_turnovers": [None, 0.25],
                    "group_counts": [4, 4]}]
    monotonicity = {0: [(1, 0.15), (2, 0.10), (3, 0.05), (4, 0.03)]}
    _add_quantile_summary(row, offset_rows, monotonicity, 252)
    assert row["group1_mean_period_return"] == pytest.approx(0.15)
    assert row["group1_mean_one_way_turnover"] == pytest.approx(0.5)
    assert row["group1_breakeven_cost"] == pytest.approx(0.3)
    assert row["long_short_mean_period_return"] == pytest.approx(0.12)
    assert row["long_short_mean_one_way_turnover"] == pytest.approx(0.75)
    assert row["long_short_breakeven_cost"] == pytest.approx(0.16)
    assert row["monotonicity"] == pytest.approx(1.0)
    # no universe series -> excess stays empty instead of being invented
    assert row["group1_excess_annualized_return"] is None


def test_long_excess_is_relative_to_equal_weight_universe_mean():
    row = {"label_id": "ret_o2o_5"}
    offset_rows = [{"rebalance_offset": 0, "dates": [date(2020, 1, 2), date(2020, 1, 28), date(2020, 2, 24)],
                    "long_returns": [0.10, 0.20, -0.05], "short_returns": [0.0, 0.0, 0.0],
                    "long_turnovers": [None, 0.5, 0.5], "short_turnovers": [None, 0.5, 0.5],
                    "group_counts": [4, 4, 4], "universe_returns": [0.04, 0.10, 0.0]}]
    _add_quantile_summary(row, offset_rows, {}, 252)
    excess = np.asarray([0.06, 0.10, -0.05])
    expected = performance_metrics(excess, [d for d in offset_rows[0]["dates"]], 252 / 5)
    assert row["group1_excess_annualized_return"] == pytest.approx(expected["annualized_return"])
    assert row["group1_excess_sharpe"] == pytest.approx(expected["sharpe"])
    assert row["group1_excess_max_drawdown"] == pytest.approx(expected["max_drawdown"])
    assert row["group1_excess_max_drawdown"] == pytest.approx(-0.05)


def _configs(tmp_path):
    destination = tmp_path / "configs"
    destination.mkdir()
    for filename in ("tushare_tables.yaml", "data_middle_layer.yaml",
                     "factor_research.yaml", "factor_registry.yaml"):
        shutil.copy2(PROJECT_ROOT / "configs" / filename, destination / filename)
    path = destination / "factor_research.yaml"
    research = yaml.safe_load(path.read_text(encoding="utf-8"))
    research["sample"].update(evaluation_start="20200302", in_sample_end="20200312",
                              quote_coverage_end="20200317", min_cross_section_count=6,
                              quantiles=4, min_quantiles=2)
    research["preprocessing"].update(universes=["all_a_ex_st"], processes=[
        {"process_id": "ws_z", "neutralize": False}])
    research["evaluation"].update(segment_horizons=[5], quantile_min_group_size=1)
    path.write_text(yaml.safe_dump(research, allow_unicode=True), encoding="utf-8")
    return destination


def _publish(store, layer, name, rows, key):
    table = pa.Table.from_pylist(rows)
    store.db.register(f"{name}_input", table)
    result = store.publish(layer, name, f"SELECT * FROM {name}_input", key)
    store.db.unregister(f"{name}_input")
    return result


def _build_panel_store(tmp_path):
    config_root = _configs(tmp_path)
    store = Store(Paths(PROJECT_ROOT / "tests" / "fixtures" / "golden_stage2",
                        tmp_path / "middle"), config_root=config_root)
    dates = [date(2020, 3, 2) + timedelta(days=i) for i in range(12)]
    codes = [f"SA{i:03d}.SZ" for i in range(1, 9)]
    _publish(store, "l1", "daily_calendar",
             [{"trade_date": day, "trade_index": i + 1, "exchange": "SSE",
               "calendar_start": dates[0], "calendar_end": dates[-1],
               "prev_trade_date": dates[i - 1] if i else None,
               "next_trade_date": dates[i + 1] if i + 1 < len(dates) else None}
              for i, day in enumerate(dates)], ["trade_date"])
    processed, market_values, labels = [], [], []
    for day_index, day in enumerate(dates):
        for stock_index, code in enumerate(codes):
            processed.append({"trade_date": day, "ts_code": code, "factor_id": "rev_20",
                              "universe_id": "all_a_ex_st", "process_id": "ws_z",
                              "value": float((stock_index + day_index) % 8 + 1)})
            market_values.append({"trade_date": day, "ts_code": code, "factor_id": "log_circ_mv",
                                  "value": float(20 + stock_index)})
            for horizon in (1, 5):
                labels.append({"trade_date": day, "ts_code": code,
                               "label_id": f"ret_o2o_{horizon}",
                               "ret": ((stock_index * 2 + day_index) % 7 - 3) / 100,
                               "entry_open_at_up_limit": bool(day_index == 2 and stock_index == 0)})
    _publish(store, "l3", "factor_processed", processed,
             ["trade_date", "ts_code", "factor_id", "universe_id", "process_id"])
    _publish(store, "l3", "factor_value", market_values, ["trade_date", "ts_code", "factor_id"])
    _publish(store, "l3", "forward_return", labels, ["trade_date", "ts_code", "label_id"])
    members = [{"trade_date": day, "index_code": "000300.SH", "con_code": code}
               for day in dates for code in codes[:4]]
    _publish(store, "l3", "daily_index_member", members, ["trade_date", "index_code", "con_code"])
    return store, config_root


@pytest.fixture(scope="module")
def evaluated(tmp_path_factory):
    store, config_root = _build_panel_store(tmp_path_factory.mktemp("evaluation"))
    result = evaluate_factors(store, factor_ids=["rev_20"], process_ids=["ws_z"],
                              horizons=[1, 5], config_root=config_root)
    yield store, config_root, result
    store.close()


def test_evaluation_panel_products_and_segments(evaluated):
    store, _, result = evaluated
    ic = store.output_relation("l4", "factor_ic_daily")
    quantiles = store.output_relation("l4", "factor_quantile_return")
    summary = store.output_relation("l4", "factor_summary")
    assert result["factor_ic_daily"]["rows"] > 0
    assert store.rows(f"SELECT min(trade_date) AS lo, max(trade_date) AS hi FROM {ic}")[0] == {
        "lo": date(2020, 3, 2), "hi": date(2020, 3, 12)}
    segments = store.rows(f"SELECT label_id, segment_id, count(*) AS n FROM {ic} "
                          "GROUP BY label_id, segment_id ORDER BY label_id, segment_id")
    assert {row["segment_id"] for row in segments if row["label_id"] == "ret_o2o_1"} == {"full"}
    assert {row["segment_id"] for row in segments if row["label_id"] == "ret_o2o_5"} >= {
        "full", "cap_1", "cap_2", "cap_3", "index_member_hs300"}
    offsets = store.rows(f"SELECT DISTINCT rebalance_offset FROM {quantiles} "
                         "WHERE label_id='ret_o2o_5' AND segment_id='full' ORDER BY rebalance_offset")
    assert [row["rebalance_offset"] for row in offsets] == [0, 1, 2, 3, 4]
    first_turnover = store.rows(f"SELECT turnover FROM {quantiles} WHERE label_id='ret_o2o_5' "
                                "AND segment_id='full' AND rebalance_offset=0 AND group_id=1 "
                                "ORDER BY trade_date LIMIT 1")
    assert first_turnover[0]["turnover"] is None
    periods = store.rows(f"SELECT DISTINCT period_id FROM {summary} WHERE label_id='ret_o2o_1' "
                         "AND segment_id='full' ORDER BY period_id")
    assert [row["period_id"] for row in periods] == ["full", "in_sample", "year:2020"]
    assert read_trial_log(store)[-1]["oos_accessed"] is False


def test_summary_reconciles_to_daily_ic(evaluated):
    store, _, _ = evaluated
    ic = store.output_relation("l4", "factor_ic_daily")
    summary = store.output_relation("l4", "factor_summary")
    daily = store.rows(f"SELECT rank_ic FROM {ic} WHERE label_id='ret_o2o_5' "
                       "AND sample_mode='theoretical' AND segment_id='full' ORDER BY trade_date")
    row = store.rows(f"SELECT * FROM {summary} WHERE label_id='ret_o2o_5' "
                     "AND sample_mode='theoretical' AND segment_id='full' AND period_id='full'")[0]
    values = [item["rank_ic"] for item in daily if item["rank_ic"] is not None]
    assert row["rank_ic_n_days"] == len(values)
    assert row["rank_ic_mean"] == pytest.approx(float(np.mean(values)))
    assert row["rank_ic_std"] == pytest.approx(float(np.std(values)))
    assert row["rank_ic_t_stat"] == pytest.approx(newey_west_t(values, 5))
    assert row["rebalance_offsets"] == 5
    assert row["group1_n_periods"] > 0 and row["long_short_n_periods"] > 0
    assert row["group1_mean_one_way_turnover"] > 0
    assert row["long_short_mean_one_way_turnover"] > 0


def test_summary_excess_matches_equal_weight_mean_of_valid_sample(evaluated):
    store, _, _ = evaluated
    quantile = store.output_relation("l4", "factor_quantile_return")
    summary = store.output_relation("l4", "factor_summary")
    row = store.rows(f"SELECT * FROM {summary} WHERE label_id='ret_o2o_5' AND sample_mode='theoretical' "
                     "AND segment_id='full' AND period_id='full'")[0]
    daily = store.rows(f"""SELECT rebalance_offset, trade_date,
        max(CASE WHEN group_id=1 THEN ret END) AS long_ret,
        sum(n*ret)/sum(n) AS universe_ret
        FROM {quantile} WHERE label_id='ret_o2o_5' AND sample_mode='theoretical' AND segment_id='full'
        GROUP BY 1,2 ORDER BY 1,2""")
    by_offset = {}
    for item in daily:
        by_offset.setdefault(item["rebalance_offset"], []).append(item)
    sharpes = []
    for items in by_offset.values():
        metrics = performance_metrics([i["long_ret"] - i["universe_ret"] for i in items],
                                      [i["trade_date"] for i in items], 252 / 5)
        if metrics["sharpe"] is not None:
            sharpes.append(metrics["sharpe"])
    if sharpes:
        assert row["group1_excess_sharpe"] == pytest.approx(float(np.mean(sharpes)))
    assert row["group1_excess_max_drawdown"] is not None


def test_evaluation_is_reproducible_except_append_only_trial_ids(evaluated):
    store, config_root, first = evaluated
    second = evaluate_factors(store, factor_ids=["rev_20"], process_ids=["ws_z"],
                              horizons=[1, 5], config_root=config_root)
    for name in ("factor_ic_daily", "factor_quantile_return", "factor_summary"):
        assert second[name]["sha256"] == first[name]["sha256"], name
    assert len(read_trial_log(store)) == 2


def test_custom_universe_evaluation_uses_only_its_processed_panel(tmp_path):
    store, config_root = _build_panel_store(tmp_path)
    with store:
        processed = store.output_relation("l3", "factor_processed")
        store.publish("l3", "factor_processed",
                      f"SELECT * EXCLUDE (universe_id),'fixture_pool' AS universe_id FROM {processed}",
                      ["trade_date", "ts_code", "factor_id", "universe_id", "process_id"])
        result = evaluate_factors(store, factor_ids=["rev_20"], process_ids=["ws_z"],
                                  horizons=[1, 5], config_root=config_root,
                                  custom_universe_id="fixture_pool")
        assert result["factor_summary"]["rows"] > 0
        summary = store.output_relation("l4", "factor_summary")
        assert store.rows(f"SELECT DISTINCT universe_id FROM {summary}") == [{"universe_id": "fixture_pool"}]
        with pytest.raises(ValueError, match="isolated"):
            evaluate_factors(store, factor_ids=["rev_20"], config_root=config_root,
                             merge_existing=True, custom_universe_id="fixture_pool")


def test_out_of_sample_second_access_is_rejected_before_build(evaluated):
    store, config_root, _ = evaluated
    append_trial_log(store, [{"factor_id": "rev_20", "factor_version": 1,
                              "oos_accessed": True, "config_root": config_root}])
    with pytest.raises(PermissionError, match="Out-of-sample access denied"):
        evaluate_factors(store, start="2020-03-13", end="2020-03-17", factor_ids=["rev_20"],
                         process_ids=["ws_z"], horizons=[1], include_out_of_sample=True,
                         config_root=config_root)


def _quick_eval_store(tmp_path, poison_after_sample=False):
    config_root = _configs(tmp_path)
    store = Store(Paths(PROJECT_ROOT / "tests" / "fixtures" / "golden_stage2", tmp_path / "middle"),
                  config_root=config_root)
    research = yaml.safe_load((config_root / "factor_research.yaml").read_text(encoding="utf-8"))
    universe_id = research["composition"]["universe_id"]
    dates = [date(2020, 3, 2) + timedelta(days=i) for i in range(12)]   # in_sample_end = 2020-03-12
    codes = [f"SA{i:03d}.SZ" for i in range(1, 9)]
    labels, universe = [], []
    for day_index, day in enumerate(dates):
        for stock_index, code in enumerate(codes):
            universe.append({"trade_date": day, "ts_code": code, "universe_id": universe_id,
                             "is_in_universe": stock_index != 7})
            sample_ret = ((stock_index * 2 + day_index) % 7 - 3) / 100
            ret = 5.0 if poison_after_sample and day > date(2020, 3, 12) else sample_ret
            for horizon in (5, 20):
                labels.append({"trade_date": day, "ts_code": code, "label_id": f"ret_o2o_{horizon}",
                               "ret": ret})
    _publish(store, "l2", "daily_research_universe", universe, ["trade_date", "ts_code", "universe_id"])
    _publish(store, "l3", "forward_return", labels, ["trade_date", "ts_code", "label_id"])
    return store, config_root, dates, codes


def _quick_frame(dates, codes):
    return pd.DataFrame([{"trade_date": pd.Timestamp(day), "ts_code": code, "value": float((i + j) % 8 + 1)}
                         for j, day in enumerate(dates) for i, code in enumerate(codes)])


def test_quick_eval_matches_formal_formulas_is_in_memory_and_in_sample(tmp_path):
    from core.factor.api import quick_eval
    from core.factor.ledger import read_ledger
    store, config_root, dates, codes = _quick_eval_store(tmp_path)
    (tmp_path / "poison").mkdir()
    poisoned_store, _, _, _ = _quick_eval_store(tmp_path / "poison", poison_after_sample=True)
    frame = _quick_frame(dates, codes)
    ledger = tmp_path / "trial_ledger.jsonl"
    with store, poisoned_store:
        before = sorted(p.name for p in (tmp_path / "middle").rglob("*") if p.is_file())
        result = quick_eval(frame, "toy_factor", store=store, config_root=config_root,
                            horizons=[5], expected_direction=1, ledger_path=ledger, params={"n": 3})
        assert sorted(p.name for p in (tmp_path / "middle").rglob("*") if p.is_file()) == before
        # same frame, labels after in_sample_end poisoned: result must not change
        poisoned = quick_eval(frame, "toy_factor", store=poisoned_store, config_root=config_root,
                              horizons=[5], ledger_path=ledger)
    assert result["sample"]["out_of_sample_read"] is False
    assert result["sample"]["end"] == "2020-03-12" and result["rows_used"] == 8 * 11
    metrics = result["horizons"][5]
    assert poisoned["horizons"][5]["rank_ic_mean"] == pytest.approx(metrics["rank_ic_mean"])
    assert poisoned["horizons"][5]["group_mean_returns"] == pytest.approx(metrics["group_mean_returns"])

    # recompute independently with the formal formulas over the universe members only
    ics, ranks = [], []
    for day_index, day in enumerate(dates[:11]):
        x = [float((i + day_index) % 8 + 1) for i in range(7)]
        y = [((i * 2 + day_index) % 7 - 3) / 100 for i in range(7)]
        ranks.append(rank_ic(x, y))
        ics.append(None)
    stats = summarize_ic([0.0] * len(ranks), ranks, 5, 252)
    assert metrics["n_days"] == len(ranks)
    assert metrics["rank_ic_mean"] == pytest.approx(stats["rank_ic"]["mean"])
    assert metrics["nw_t"] == pytest.approx(stats["rank_ic_t_stat"])
    assert metrics["annualized_rank_icir"] == pytest.approx(stats["annualized_rank_icir"])
    assert metrics["group_count"] >= 2 and len(metrics["group_mean_returns"]) == metrics["group_count"]
    assert metrics["long_short_mean_period_return"] == pytest.approx(
        metrics["group_mean_returns"][0] - metrics["group_mean_returns"][-1])

    rows = read_ledger(ledger)
    assert [row["source"] for row in rows] == ["quick_eval", "quick_eval"]
    assert rows[0]["factor_id"] == "toy_factor" and rows[0]["params"]["n"] == 3
    assert rows[0]["h5_nw_t"] == pytest.approx(metrics["nw_t"]) and result["trial_count"] == 1
    assert poisoned["trial_count"] == 2


def test_quick_eval_ignores_out_of_sample_rows_and_rejects_bad_input(tmp_path):
    from core.factor.api import quick_eval
    store, config_root, dates, codes = _quick_eval_store(tmp_path)
    frame = _quick_frame(dates, codes)
    ledger = tmp_path / "ledger.jsonl"
    with store:
        only_oos = frame[frame["trade_date"] > pd.Timestamp("2020-03-12")]
        with pytest.raises(ValueError, match="in-sample window"):
            quick_eval(only_oos, "toy_factor", store=store, config_root=config_root, ledger_path=ledger)
        with pytest.raises(ValueError, match="duplicate"):
            quick_eval(pd.concat([frame, frame.iloc[[0]]]), "toy_factor", store=store,
                       config_root=config_root, ledger_path=ledger)
        with pytest.raises(ValueError, match="non-finite"):
            bad = frame.copy()
            bad.loc[0, "value"] = float("nan")
            quick_eval(bad, "toy_factor", store=store, config_root=config_root, ledger_path=ledger)
        with pytest.raises(ValueError, match="Unsupported horizons"):
            quick_eval(frame, "toy_factor", store=store, config_root=config_root, horizons=[7],
                       ledger_path=ledger)
        with pytest.raises(TypeError):
            quick_eval(frame.values, "toy_factor", store=store, config_root=config_root, ledger_path=ledger)
    assert not ledger.exists()   # rejected calls leave no ledger row


def _legacy_evaluation_inputs(store, processed, market_cap, labels, index_members,
                              horizons, index_codes, start, end):
    """Original per-horizon/member LEFT JOIN semantics, kept only as a test oracle."""
    from core.data.store import qs
    from core.market.prices import date_window
    joins, columns = [], ["p.trade_date", "p.ts_code", "mv.value AS log_circ_mv"]
    for h in horizons:
        joins.append(f"LEFT JOIN (SELECT * FROM {labels} WHERE label_id='ret_o2o_{h}') l{h} "
                     f"ON l{h}.trade_date=p.trade_date AND l{h}.ts_code=p.ts_code")
        columns.extend([f"l{h}.ret AS ret_{h}", f"l{h}.entry_open_at_up_limit AS limit_{h}"])
    for segment, code in index_codes.items():
        joins.append(f"LEFT JOIN (SELECT DISTINCT trade_date, con_code AS ts_code "
                     f"FROM {index_members} WHERE index_code={qs(code)}) {segment} "
                     f"ON {segment}.trade_date=p.trade_date AND {segment}.ts_code=p.ts_code")
        columns.append(f"({segment}.ts_code IS NOT NULL) AS member_{segment}")
    store.db.execute(f"""CREATE OR REPLACE TEMP TABLE evaluation_inputs AS
        SELECT {', '.join(columns)} FROM (SELECT DISTINCT trade_date, ts_code FROM {processed}) p
        LEFT JOIN (SELECT * FROM {market_cap} WHERE factor_id='log_circ_mv') mv
          ON mv.trade_date=p.trade_date AND mv.ts_code=p.ts_code
        {' '.join(joins)} WHERE {date_window(store, start, end, 'p.trade_date')}""")
    return "evaluation_inputs"


@pytest.mark.parametrize("stage", ["stage1", "stage2"])
@pytest.mark.parametrize("sample_modes", [["theoretical"], ["theoretical", "tradable"]])
def test_materialized_inputs_match_legacy_all_products(tmp_path, monkeypatch, stage, sample_modes):
    from core.evaluation import builder
    store, config_root = _build_panel_store(tmp_path)
    with store:
        path = config_root / 'factor_research.yaml'
        research = yaml.safe_load(path.read_text())
        research['evaluation']['sample_modes'] = sample_modes
        path.write_text(yaml.safe_dump(research))
        store.stage = stage
        processed = store.output_relation('l3', 'factor_processed')
        rows = store.rows(f'SELECT * FROM {processed}')
        expanded = [dict(row, factor_id=factor, process_id=process,
                         value=row['value'] * scale + (i % 3) * 0.17)
                    for factor, scale in [('rev_20', 1), ('vol_20', -0.7)]
                    for process in ['ws_z', 'ws_z_industry_mv_neutral_z']
                    for i, row in enumerate(rows)]
        _publish(store, 'l3', 'factor_processed', expanded,
                 ['trade_date', 'ts_code', 'factor_id', 'universe_id', 'process_id'])
        labels = store.output_relation('l3', 'forward_return')
        rows = store.rows(f'SELECT * FROM {labels}')
        for i, row in enumerate(rows):
            if i % 13 == 0:
                row['ret'] = None
            if i % 11 == 0:
                row['entry_open_at_up_limit'] = None
        _publish(store, 'l3', 'forward_return', [r for i, r in enumerate(rows) if i % 17],
                 ['trade_date', 'ts_code', 'label_id'])
        caps = store.output_relation('l3', 'factor_value')
        cap_rows = store.rows(f'SELECT * FROM {caps}')[1:]
        _publish(store, 'l3', 'factor_value', cap_rows, ['trade_date', 'ts_code', 'factor_id'])
        kwargs = dict(factor_ids=['rev_20', 'vol_20'],
                      process_ids=['ws_z', 'ws_z_industry_mv_neutral_z'],
                      horizons=[1, 5], config_root=config_root)
        result = evaluate_factors(store, **kwargs)
        before = {name: store.db.execute(f"SELECT * FROM {store.output_relation('l4', name)} "
                  f"ORDER BY {', '.join(manifest['primary_key'])}").fetchdf()
                  for name, manifest in result.items() if name != 'factor_trial_log'}
        monkeypatch.setattr(builder, '_materialize_evaluation_inputs', _legacy_evaluation_inputs)
        result = evaluate_factors(store, **kwargs)
        for name, expected_frame in before.items():
            actual = store.db.execute(f"SELECT * FROM {store.output_relation('l4', name)} "
                     f"ORDER BY {', '.join(result[name]['primary_key'])}").fetchdf()
            pd.testing.assert_frame_equal(actual, expected_frame, check_exact=False,
                                          atol=1e-12, rtol=0)


def test_sample_modes_default_and_dual_keep_theoretical_identical(tmp_path):
    store, config_root = _build_panel_store(tmp_path)
    with store:
        kwargs = dict(factor_ids=['rev_20'], process_ids=['ws_z'], horizons=[1, 5],
                      config_root=config_root)
        result = evaluate_factors(store, **kwargs)
        before = {}
        for name, manifest in result.items():
            if name == 'factor_trial_log':
                continue
            rel = store.output_relation('l4', name)
            assert store.rows(f'SELECT DISTINCT sample_mode FROM {rel}') == [
                {'sample_mode': 'theoretical'}]
            before[name] = store.db.execute(
                f"SELECT * FROM {rel} ORDER BY {', '.join(manifest['primary_key'])}").fetchdf()
        path = config_root / 'factor_research.yaml'
        research = yaml.safe_load(path.read_text())
        research['evaluation']['sample_modes'] = ['theoretical', 'tradable']
        path.write_text(yaml.safe_dump(research))
        result = evaluate_factors(store, **kwargs)
        for name, frame in before.items():
            rel = store.output_relation('l4', name)
            assert {r['sample_mode'] for r in store.rows(f'SELECT DISTINCT sample_mode FROM {rel}')} == {
                'theoretical', 'tradable'}
            actual = store.db.execute(f"SELECT * FROM {rel} WHERE sample_mode='theoretical' "
                     f"ORDER BY {', '.join(result[name]['primary_key'])}").fetchdf()
            pd.testing.assert_frame_equal(actual, frame, check_exact=False, atol=1e-12, rtol=0)
        rel = store.output_relation('l4', 'factor_ic_daily')
        counts = store.rows(f"SELECT sample_mode,n FROM {rel} WHERE trade_date=DATE '2020-03-04' "
                            "AND label_id='ret_o2o_1' AND segment_id='full' ORDER BY sample_mode")
        assert counts == [{'sample_mode': 'theoretical', 'n': 8}, {'sample_mode': 'tradable', 'n': 7}]


@pytest.mark.parametrize('modes', [[], ['tradable'], ['other'], ['theoretical', 'theoretical'],
                                  'theoretical', None])
def test_sample_modes_reject_invalid_configuration(modes):
    from core.config.settings import evaluation_sample_modes
    with pytest.raises(ValueError, match='evaluation.sample_modes'):
        evaluation_sample_modes({'evaluation': {'sample_modes': modes}})
    assert evaluation_sample_modes({'evaluation': {}}) == ['theoretical']
