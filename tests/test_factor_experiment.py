"""Tests for the three-action per-factor experiment framework."""
import hashlib
import json
from pathlib import Path
import shutil

import pytest
import yaml

from core.config import Paths
from core.config.paths import PROJECT_ROOT
from core.data.store import Store, json_text
from core.factor import experiment as experiment_module
from core.factor.api import make_spec
from core.factor.experiment import load_experiment, run_experiment
from core.factor.plugin import factor_source_path, load_factor_compute
from core.factor.promotion import promote_experiment, promotion_checks
from core.calendar import build_calendar
from core.market.prices import build_adjusted_price
from core.market.state import build_stock_state


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _spec(factor_id="toy_factor"):
    return make_spec(
        factor_id=factor_id, category="size",
        inputs={"table": "daily_adjusted_price", "fields": ["total_mv"]},
        description="ln(total_mv * 10000)", direction=-1,
        valid_from="20180601", pit="quote visible at T close")


def test_every_accepted_base_factor_has_one_source():
    from core.factor.registry import factor_map
    accepted = [factor_id for factor_id, spec in factor_map().items() if spec["category"] != "composite"]
    for factor_id in accepted:
        assert factor_source_path(factor_id).is_file()
        assert callable(load_factor_compute(factor_id).compute)
    with pytest.raises(ValueError):
        factor_source_path("../unsafe")


def test_compute_auto_generates_immutable_experiment(tmp_path, monkeypatch):
    raw = PROJECT_ROOT / "tests" / "fixtures" / "golden_stage2"
    official = Paths(raw, tmp_path / "official_middle", tmp_path / "official_factor",
                     tmp_path / "official_strategy", tmp_path / "official_verification")
    with Store(official) as store:
        build_calendar(store)
        build_adjusted_price(store)
        build_stock_state(store)
    monkeypatch.setattr(experiment_module, "load_paths", lambda profile=None: official)
    source_root = tmp_path / "research" / "factors"
    source = source_root / "toy_factor" / "compute.py"
    source.parent.mkdir(parents=True)
    source.write_text("""import numpy as np
import pandas as pd
from core.factor.api import factor_result, output_frame
SPEC = %r
def compute(store,start=None,end=None,input_end=None,spec=None,params=None):
    frame = output_frame(store, 'l1', 'daily_adjusted_price',
        columns=['trade_date', 'ts_code', 'total_mv'], end=end, input_end=input_end)
    frame['total_mv'] = pd.to_numeric(frame['total_mv'])
    frame = frame[frame['total_mv'] > 0].copy()
    frame['value'] = np.log(frame['total_mv'] * 10000)
    return factor_result(store, frame, 'toy_factor', start=start, end=end)
""" % {**_spec(), "provenance": {"experiment_id": "exp_prior", "data_version": "dv_prior",
                                 "promoted_at_utc": "2026-12-10T00:00:00+00:00"}}, encoding="utf-8")
    result = run_experiment("toy_factor", start="20200323", end="20200331",
                            experiment_root=tmp_path / "experiments", source_root=source_root)
    root = result["root"]
    assert (root / "experiment.yaml").is_file()
    assert (root / "code/compute.py").is_file()
    assert (root / "factor_values.parquet").is_file()
    snapshot_path = root / "snapshot/configs/factor_registry.yaml"
    assert {path.name for path in snapshot_path.parent.iterdir()} == {
        "paths.yaml", "tushare_tables.yaml", "data_middle_layer.yaml",
        "factor_research.yaml", "factor_registry.yaml", "factor_admission.yaml"}
    assert snapshot_path.is_file()
    snapshot = yaml.safe_load(snapshot_path.read_text(encoding="utf-8"))
    assert "factors" not in snapshot and "registry_version" not in snapshot
    assert "factor_id" not in snapshot["toy_factor"]
    assert snapshot["toy_factor"]["description"] == "ln(total_mv * 10000)"
    assert snapshot["toy_factor"]["provenance"]["experiment_id"] == "exp_prior"
    assert result["experiment"]["params"] == {}
    assert "formula" not in snapshot["toy_factor"] and "unit" not in snapshot["toy_factor"]
    assert "\n\ntoy_factor:" in snapshot_path.read_text(encoding="utf-8")
    assert result["manifest"]["truncation"]["passed"] is None
    assert result["manifest"]["truncation"]["status"] == "not_requested"
    audited = run_experiment("toy_factor", start="20200323", end="20200331",
                             experiment_root=tmp_path / "experiments", source_root=source_root,
                             verification="audit")
    assert audited["manifest"]["truncation"]["passed"] is True
    loaded = load_experiment(root / "factor_values.parquet")
    assert loaded[1]["factor_id"] == "toy_factor"
    with pytest.raises(FileExistsError):
        run_experiment("toy_factor", start="20200323", end="20200331",
                       experiment_root=tmp_path / "experiments", source_root=source_root)
    (root / "factor_values.parquet").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="hash mismatch"):
        load_experiment(root)


def test_legacy_factor_registry_snapshot_is_rejected():
    from core.factor.registry import normalize_factor_registry
    with pytest.raises(ValueError, match="Legacy factors list"):
        normalize_factor_registry({"registry_version": 1, "factors": [_spec()]})
    body = {key: value for key, value in _spec().items() if key != "factor_id"}
    normalized = normalize_factor_registry({"toy_factor": body})["factors"][0]
    assert normalized == _spec()


def test_registry_provenance_round_trip_and_stage2_dry_run(tmp_path):
    from core.factor.registry import factor_map, factor_registry_block, factor_registry_text, load_factor_registry, normalize_factor_spec
    from core.pipeline.stage2 import run_stage2_pipeline
    baseline = _spec("baseline_factor")
    promoted = {**_spec(), "provenance": {"experiment_id": "exp_test", "data_version": "dv_test",
                                         "promoted_at_utc": "2026-12-10T00:00:00+00:00"}}
    assert normalize_factor_spec(promoted) == promoted
    assert yaml.safe_load(factor_registry_block(promoted))["toy_factor"]["provenance"] == promoted["provenance"]
    (tmp_path / "factor_registry.yaml").write_text(factor_registry_text([baseline, promoted]), encoding="utf-8")
    assert load_factor_registry(tmp_path)["factors"] == [baseline, promoted]
    assert "provenance" not in factor_map(tmp_path)["baseline_factor"]
    result = run_stage2_pipeline(dry_run=True, factors=["toy_factor"], config_root=tmp_path)
    assert result["factors"] == ["toy_factor"] and result["dry_run"]


def test_stage3_factor_coverage_accepts_provenance(tmp_path, monkeypatch):
    from core.factor.registry import factor_map
    from core.strategy import admission
    from test_stage3_inputs import test_snapshot_admission_passes_and_rejects_oos_on_fictional_bundle
    def with_provenance(config_root):
        return {factor_id: {**spec, "provenance": {"experiment_id": "exp_test", "data_version": "dv_test",
                                                 "promoted_at_utc": "2026-12-10T00:00:00+00:00"}}
                for factor_id, spec in factor_map(config_root).items()}
    monkeypatch.setattr(admission, "factor_map", with_provenance)
    test_snapshot_admission_passes_and_rejects_oos_on_fictional_bundle(tmp_path)


def _promotion_fixture(tmp_path, monkeypatch):
    source_root = tmp_path / "research" / "factors"
    source = source_root / "toy_factor" / "compute.py"
    source.parent.mkdir(parents=True)
    source.write_text("def compute():\n    return None\n", encoding="utf-8")
    root = tmp_path / "experiment"
    (root / "code").mkdir(parents=True)
    (root / "evaluation").mkdir()
    (root / "code/compute.py").write_bytes(source.read_bytes())
    (root / "factor_values.parquet").write_bytes(b"test values")
    metrics = []
    for horizon in (5, 20):
        metrics.append({"label_id": f"ret_o2o_{horizon}", "period_id": "in_sample",
                        "rank_ic_n_days": 100, "rank_ic_mean": 0.03, "rank_icir": 0.3,
                        "rank_ic_t_stat": 3.8})
    from core.factor import promotion as promotion_module
    official = Paths(PROJECT_ROOT / "tests" / "fixtures" / "golden_stage2",
                     tmp_path / "official_middle", tmp_path / "official_factor")
    tables = [("l1", name) for name in ("daily_calendar", "daily_adjusted_price", "daily_stock_state")]
    tables += [("l2", name) for name in ("daily_research_universe", "research_universe_config")]
    tables += [("l3", name) for name in ("daily_industry", "daily_index_member", "forward_return", "factor_value")]
    for layer, name in tables:
        target = official.output(layer, name, "manifest.json")
        target.parent.mkdir(parents=True)
        target.write_text(json_text({"table": name, "sha256": "fixture"}), encoding="utf-8")
    monkeypatch.setattr(promotion_module, "load_paths", lambda: official)
    upstream = experiment_module.evaluation_upstream(official)
    version = {"upstream": upstream, "data_version": experiment_module.upstream_data_version(upstream),
               "universe_config_id": "rules_test"}
    summary = {"technical_passed": True, "metrics": metrics, "peer_correlations": [], **version}
    (root / "evaluation/summary.json").write_text(json_text(summary), encoding="utf-8")
    (root / "evaluation/report.md").write_text("ok\n", encoding="utf-8")
    evaluation = {"technical_passed": True, "summary_sha256": _sha(root / "evaluation/summary.json"),
                  "report_sha256": _sha(root / "evaluation/report.md"), **version}
    (root / "evaluation/manifest.json").write_text(json_text(evaluation), encoding="utf-8")
    manifest = {"factor_values": {"sha256": _sha(root / "factor_values.parquet")},
                "code_sha256": _sha(source)}
    (root / "manifest.json").write_text(json_text(manifest), encoding="utf-8")
    experiment = {"experiment_id": "exp_test", "factor_id": "toy_factor", "status": "computed",
                  "factor_spec": _spec(), "code_sha256": _sha(source)}
    (root / "experiment.yaml").write_text(yaml.safe_dump(experiment), encoding="utf-8")
    registry = tmp_path / "factor_registry.yaml"
    registry.write_text("existing: {}\n", encoding="utf-8")
    policy = yaml.safe_load((PROJECT_ROOT / "configs/factor_admission.yaml").read_text())
    (tmp_path / "factor_admission.yaml").write_text(yaml.safe_dump(policy), encoding="utf-8")
    return root, source_root, registry


def test_promotion_requires_approval_and_appends_atomically(tmp_path, monkeypatch):
    root, source_root, registry = _promotion_fixture(tmp_path, monkeypatch)
    original = registry.read_text()
    with pytest.raises(ValueError, match="manual_approval_required"):
        promote_experiment(root, registry_path=registry, source_root=source_root)
    assert registry.read_text() == original
    result = promote_experiment(root, approve=True, registry_path=registry, source_root=source_root)
    assert result["promoted"] and (root / "promotion.json").is_file()
    saved = yaml.safe_load(registry.read_text())
    assert list(saved) == ["existing", "toy_factor"]
    assert "factor_id" not in saved["toy_factor"]
    assert saved["toy_factor"]["description"] == "ln(total_mv * 10000)"
    assert "formula" not in saved["toy_factor"] and "unit" not in saved["toy_factor"]
    assert "\n\ntoy_factor:" in registry.read_text()
    record = json.loads((root / "promotion.json").read_text())
    assert record["experiment_id"] == saved["toy_factor"]["provenance"]["experiment_id"] == "exp_test"
    assert record["data_version"] == saved["toy_factor"]["provenance"]["data_version"]
    assert record["data_version"] == record["checks"]["current_data_version"]
    assert record["provenance"] == saved["toy_factor"]["provenance"]
    assert record["universe_config_id"] == "rules_test"
    from datetime import datetime
    assert datetime.fromisoformat(saved["toy_factor"]["provenance"]["promoted_at_utc"]).utcoffset().total_seconds() == 0
    assert "provenance" not in yaml.safe_load((root / "experiment.yaml").read_text())["factor_spec"]
    with pytest.raises(ValueError, match="already exists"):
        promote_experiment(root, approve=True, registry_path=registry, source_root=source_root)


@pytest.mark.parametrize("table", ["l2/research_universe_config", "l3/forward_return"])
def test_promotion_rejects_upstream_changed_after_evaluation(tmp_path, monkeypatch, table):
    from core.factor import promotion as promotion_module
    root, source_root, registry = _promotion_fixture(tmp_path, monkeypatch)
    layer, name = table.split("/")
    manifest = promotion_module.load_paths().output(layer, name, "manifest.json")
    manifest.write_text(manifest.read_text() + "\n", encoding="utf-8")
    original = registry.read_bytes()
    with pytest.raises(ValueError, match="upstream_changed_after_evaluation"):
        promote_experiment(root, approve=True, registry_path=registry, source_root=source_root)
    assert registry.read_bytes() == original
    checks = json.loads((root / "promotion.json").read_text())["checks"]
    assert checks["failures"] == ["upstream_changed_after_evaluation"]
    assert checks["changed_upstream"] == [table]
    assert checks["data_version"] != checks["current_data_version"] and "Re-evaluate" in checks["next"]


def test_promotion_rejects_unrecorded_evaluation_upstream(tmp_path, monkeypatch):
    root, source_root, registry = _promotion_fixture(tmp_path, monkeypatch)
    path = root / "evaluation/manifest.json"
    manifest = json.loads(path.read_text())
    del manifest["upstream"]
    manifest.pop("data_version")
    path.write_text(json_text(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="evaluation_upstream_unrecorded"):
        promote_experiment(root, approve=True, registry_path=registry, source_root=source_root)
    checks = json.loads((root / "promotion.json").read_text())["checks"]
    assert checks["data_version"] is None and checks["current_data_version"].startswith("dv_")
    assert checks["changed_upstream"] == [] and "Re-evaluate" in checks["next"]


def test_promotion_rejects_source_changed_after_evaluation(tmp_path, monkeypatch):
    root, source_root, registry = _promotion_fixture(tmp_path, monkeypatch)
    source = factor_source_path("toy_factor", source_root)
    source.write_text("def compute():\n    return 'changed'\n", encoding="utf-8")
    experiment = yaml.safe_load((root / "experiment.yaml").read_text())
    checks = promotion_checks(root, experiment, approve=True,
                              policy_root=registry.parent, source_root=source_root)
    assert not checks["passed"] and "source_changed_after_evaluation" in checks["failures"]


def test_promotion_reports_trial_count_and_raises_nw_t_threshold(tmp_path, monkeypatch):
    from core.factor.ledger import append_ledger, count_trials, read_ledger
    root, source_root, registry = _promotion_fixture(tmp_path, monkeypatch)
    experiment = yaml.safe_load((root / "experiment.yaml").read_text())
    ledger = tmp_path / "trial_ledger.jsonl"
    kwargs = dict(approve=True, policy_root=registry.parent, source_root=source_root, ledger_path=ledger)
    checks = promotion_checks(root, experiment, **kwargs)
    assert checks["passed"] and checks["trial_count"] == 0 and checks["required_min_abs_nw_t"] == 3

    for _ in range(10):
        append_ledger(ledger, factor_id="toy_factor", source="experiment", metrics={"h5_nw_t": 4.2})
    append_ledger(ledger, factor_id="other_factor", source="quick_eval")
    assert count_trials(ledger, "toy_factor") == 10 and len(read_ledger(ledger)) == 11
    checks = promotion_checks(root, experiment, **kwargs)
    assert checks["trial_count"] == 10 and checks["required_min_abs_nw_t"] == 3.5
    assert checks["passed"]

    for _ in range(20):
        append_ledger(ledger, factor_id="toy_factor", source="quick_eval")
    checks = promotion_checks(root, experiment, **kwargs)
    assert checks["required_min_abs_nw_t"] == 4.0
    assert not checks["passed"] and checks["failures"] == ["abs_nw_t:h20", "abs_nw_t:h5"]


def test_ledger_is_append_only_and_records_primary_horizon_metrics(tmp_path):
    from core.factor.ledger import append_ledger, horizon_metrics, ledger_path_for_experiment, read_ledger
    path = ledger_path_for_experiment(tmp_path / "experiments" / "toy_factor" / "exp_1")
    assert path == tmp_path / "experiments" / "trial_ledger.jsonl"
    rows = [{"label_id": "ret_o2o_5", "rank_ic_mean": 0.03, "rank_ic_t_stat": 3.1},
            {"label_id": "ret_o2o_10", "rank_ic_mean": 0.9, "rank_ic_t_stat": 9.0},
            {"label_id": "ret_o2o_20", "rank_ic_mean": 0.04, "rank_ic_t_stat": 2.2}]
    metrics = horizon_metrics(rows)
    assert metrics == {"h5_rank_ic": 0.03, "h5_nw_t": 3.1, "h20_rank_ic": 0.04, "h20_nw_t": 2.2}
    append_ledger(path, factor_id="toy_factor", source="experiment", experiment_id="exp_1",
                  params={"n": 5}, universe="all_a", code_sha256="abc", data_version="dv_first", metrics=metrics)
    original = path.read_bytes()
    append_ledger(path, factor_id="toy_factor", source="quick_eval", data_version="dv_second")
    assert path.read_bytes().startswith(original)
    from core.factor.ledger import count_trials
    assert count_trials(path, "toy_factor") == 2
    saved = read_ledger(path)
    assert [row["source"] for row in saved] == ["experiment", "quick_eval"]
    assert saved[0]["experiment_id"] == "exp_1" and saved[0]["params"] == {"n": 5}
    assert saved[0]["universe"] == "all_a" and saved[0]["code_sha256"] == "abc"
    assert saved[0]["h5_nw_t"] == 3.1 and saved[0]["logged_at_utc"]
    assert [row["data_version"] for row in saved] == ["dv_first", "dv_second"]


@pytest.mark.parametrize("universe", [None, "pool_a"])
def test_evaluation_records_official_upstream_and_data_version(tmp_path, monkeypatch, universe):
    from test_evaluation import _build_panel_store, _publish
    from core.factor.registry import factor_registry_text

    root, _, _ = _promotion_fixture(tmp_path, monkeypatch)
    shutil.rmtree(root / "evaluation")
    store, config_root = _build_panel_store(tmp_path)
    store.stage = "stage2"
    with store:
        for name, key in (("factor_value", ["trade_date", "ts_code", "factor_id"]),
                          ("factor_processed", ["trade_date", "ts_code", "factor_id", "universe_id", "process_id"])):
            store.db.execute(f"CREATE TEMP TABLE fixture_{name} AS SELECT * FROM {store.output_relation('l3', name)}")
            store.publish("l3", name, f"SELECT * FROM fixture_{name}", key, partition_by="factor_id")
        rows = store.rows("SELECT trade_date,ts_code,value FROM " +
                          store.output_relation("l3", "factor_processed"))
        prices = [{"trade_date": row["trade_date"], "ts_code": row["ts_code"]} for row in rows]
        _publish(store, "l1", "daily_adjusted_price", prices, ["trade_date", "ts_code"])
        _publish(store, "l1", "daily_stock_state", [{**row, "historical_name": "Toy"} for row in prices],
                 ["trade_date", "ts_code"])
        _publish(store, "l3", "daily_industry", [{**row, "industry_pit_status": "strict", "l1_code": "toy"} for row in prices],
                 ["trade_date", "ts_code"])
        selected = universe or "all_a_ex_st"
        member_table = "custom_research_universe" if universe else "daily_research_universe"
        config_table = "custom_research_universe_config" if universe else "research_universe_config"
        _publish(store, "l2", member_table,
                 [{**row, "universe_id": selected, "is_in_universe": True} for row in prices],
                 ["trade_date", "ts_code", "universe_id"])
        _publish(store, "l2", config_table,
                 [{"universe_id": selected, "config_id": "rules_test", "status": "active"}], ["universe_id"])
        research_path = config_root / "factor_research.yaml"
        research = yaml.safe_load(research_path.read_text())
        research["composition"]["universe_id"] = "all_a_ex_st"
        research["preprocessing"]["min_cross_section"] = 6
        research_path.write_text(yaml.safe_dump(research), encoding="utf-8")
        snapshot = root / "snapshot" / "configs"
        shutil.copytree(config_root, snapshot)
        (snapshot / "factor_registry.yaml").write_text(factor_registry_text([_spec()]), encoding="utf-8")
        values = root / "factor_values.parquet"
        store.db.execute(f"COPY (SELECT trade_date,ts_code,'toy_factor' AS factor_id,value FROM "
                         f"{store.output_relation('l3', 'factor_processed')}) TO '{values}' (FORMAT PARQUET)")
        manifest = json.loads((root / "manifest.json").read_text())
        manifest["factor_values"]["sha256"] = _sha(values)
        (root / "manifest.json").write_text(json_text(manifest), encoding="utf-8")
        metadata = yaml.safe_load((root / "experiment.yaml").read_text())
        metadata.update(start="20200302", end="20200312")
        (root / "experiment.yaml").write_text(yaml.safe_dump(metadata), encoding="utf-8")
        official = store.paths
    monkeypatch.setattr(experiment_module, "load_paths", lambda profile=None: official)
    summary = experiment_module.evaluate_experiment(root, universe=universe,
                                                     ledger_path=tmp_path / "trial_ledger.jsonl")
    evaluation = root / "evaluation" if universe is None else root / "evaluations" / universe
    saved = json.loads((evaluation / "manifest.json").read_text())
    expected = experiment_module.evaluation_upstream(official, universe)
    assert saved["upstream"] == summary["upstream"] == expected
    expected_version = "dv_" + hashlib.sha256(json_text(dict(sorted(expected.items()))).encode("utf-8")).hexdigest()[:16]
    assert saved["data_version"] == summary["data_version"] == expected_version
    assert saved["data_version"] == experiment_module.upstream_data_version(dict(reversed(list(expected.items()))))
    assert saved["upstream"]["l3/factor_value"] == _sha(official.output("l3", "factor_value", "manifest.json"))
    assert saved["upstream"]["l3/factor_value"] != _sha(evaluation / "l3/factor_value/manifest.json")
    assert len(expected) == 9
    from core.factor.ledger import read_ledger
    assert read_ledger(tmp_path / "trial_ledger.jsonl")[0]["data_version"] == saved["data_version"]
    if universe is None:
        assert saved["universe_config_id"] == summary["universe_config_id"] == "rules_test"
        assert "l2/research_universe_config" in expected
    else:
        assert saved["universe"]["config_id"] == "rules_test" and "universe_config_id" not in saved
        assert "l2/custom_research_universe_config" in expected and "l2/daily_research_universe" not in expected


def test_quick_eval_versions_actual_inputs_and_keeps_cumulative_trials(tmp_path):
    from test_evaluation import _quick_eval_store, _quick_frame
    from core.evaluation.quick import quick_eval
    from core.factor.ledger import read_ledger
    store, config_root, dates, codes = _quick_eval_store(tmp_path)
    ledger = tmp_path / "ledger.jsonl"
    tables = [("l2", "daily_research_universe"), ("l3", "forward_return")]
    frame = _quick_frame(dates, codes)
    with store:
        expected = experiment_module.upstream_data_version(experiment_module.evaluation_upstream(store.paths, tables=tables))
        first = quick_eval(frame, "toy_factor", store=store, config_root=config_root, ledger_path=ledger)
        manifest = store.output("l3", "forward_return", "manifest.json")
        manifest.write_text(manifest.read_text() + "\n", encoding="utf-8")
        second = quick_eval(frame, "toy_factor", store=store, config_root=config_root, ledger_path=ledger)
    records = read_ledger(ledger)
    assert records[0]["data_version"] == first["data_version"] == expected
    assert records[1]["data_version"] == second["data_version"] != expected
    assert first["trial_count"] == 1 and second["trial_count"] == 2
    assert first["horizons"] == second["horizons"]


def test_run_and_evaluate_computes_then_evaluates_and_cli_validates_flags(tmp_path, monkeypatch):
    calls = []
    root = tmp_path / "experiments" / "toy_factor" / "exp_1"

    def fake_run(factor_id, profile=None, **kwargs):
        calls.append(("run", factor_id, kwargs["start"]))
        return {"root": root, "experiment": {"experiment_id": "exp_1", "rows": 3}, "manifest": {}}

    def fake_evaluate(path, profile=None, universe=None):
        calls.append(("evaluate", path, universe))
        return {"query_scope": {"universe_id": universe or "main"}}

    monkeypatch.setattr(experiment_module, "run_experiment", fake_run)
    monkeypatch.setattr(experiment_module, "evaluate_experiment", fake_evaluate)
    result, summary = experiment_module.run_and_evaluate("toy_factor", universe="pool_a", start="20200101")
    assert calls == [("run", "toy_factor", "20200101"), ("evaluate", root, "pool_a")]
    assert result["root"] == root and summary["query_scope"]["universe_id"] == "pool_a"

    import subprocess, sys
    completed = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "run_factor_experiment.py"),
         "toy_factor", "--universe", "pool_a"], capture_output=True, text=True)
    assert completed.returncode == 2 and "--universe requires --evaluate" in completed.stderr


@pytest.mark.parametrize('different', [False, True])
def test_experiment_audit_helper_preserves_cutoff_and_rejects_mismatch(tmp_path, golden_stage2_root,
                                                                     different):
    from types import SimpleNamespace
    from core.quality.audit import run_experiment_audit
    calls = []
    with Store(Paths(golden_stage2_root, tmp_path / 'middle'), stage='stage2') as store:
        store.db.execute("CREATE TEMP TABLE experiment_full AS SELECT DATE '2020-03-31' AS trade_date, "
                         "'SA001.SZ' AS ts_code, 'toy_factor' AS factor_id, 1.0 AS value")

        def compute(store, **kwargs):
            calls.append(kwargs)
            return '(SELECT trade_date,ts_code,factor_id,' + ('2.0' if different else 'value') + \
                   ' AS value FROM experiment_full)'

        module = SimpleNamespace(compute=compute)
        assert run_experiment_audit(store, module, None, {}, {}) == {
            'status': 'not_requested', 'passed': None}
        assert calls == []
        if different:
            with pytest.raises(ValueError, match='Experiment truncation mismatch'):
                run_experiment_audit(store, module, '20200331', {}, {})
        else:
            assert run_experiment_audit(store, module, '20200331', {}, {})['passed']
        assert calls == [{'start': '20200331', 'end': '20200331', 'input_end': '20200331',
                          'spec': {}, 'params': {}}]
