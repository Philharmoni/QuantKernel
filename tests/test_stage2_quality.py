"""Step 10 unified quality-gate components."""
from datetime import date, timedelta
import json

import pyarrow as pa
import pytest

from core.config import Paths
from core.data.store import Store
from core.evaluation.trial import append_trial_log
from core.factor.entry import check_factor_label_isolation, check_no_raw_access
from core.quality.stage2 import check_layering, check_oos_status, check_pit
from core.quality.audit import check_repeatability


def _publish(store, layer, name, rows, key):
    store.db.register("quality_input", pa.Table.from_pylist(rows))
    result = store.publish(layer, name, "SELECT * FROM quality_input", key)
    store.db.unregister("quality_input")
    return result


@pytest.mark.parametrize('verification', ['standard', 'audit'])
def test_stage2_gate_preserves_stage3_acceptance_report_fields(tmp_path, golden_stage2_root, monkeypatch,
                                                             verification):
    from core.quality import stage2
    from core.strategy.contract import read_stage2_acceptance_metadata

    for name in ("check_layering", "check_pit", "check_sample_modes"):
        monkeypatch.setattr(stage2, name, lambda *args, **kwargs: {"passed": True, "failures": []})
    monkeypatch.setattr(stage2, "check_oos_status", lambda _store: {
        "passed": True, "failures": [], "formal_oos_factors": ["rev_20"]})
    monkeypatch.setattr(stage2, "factor_map", lambda *args: {})
    from core.quality import audit
    truncations = []

    def truncate(*args, **kwargs):
        truncations.append(1)
        return {'passed': True, 'mismatches': [], 'compared_values': 1, 'dates': ['2020-03-31']}

    def unexpected(*args, **kwargs):
        raise AssertionError('quality-only audit must not run independent builds')

    monkeypatch.setattr(audit, 'check_truncation_invariance', truncate)
    monkeypatch.setattr(audit, 'check_repeatability', lambda *args, **kwargs: {
        'passed': True, 'failures': []})
    for name in ('_repeat_step7', '_repeat_step8', '_repeat_step9', '_run_audit_tests'):
        monkeypatch.setattr(audit, name, unexpected)
    paths = Paths(golden_stage2_root, tmp_path / "data_middle", tmp_path / "factor_research",
                  tmp_path / "strategy_research", tmp_path / "verification")
    with Store(paths, stage="stage2") as store:
        report = stage2.run_stage2_quality_gate(store, truncation_dates=['20200331'],
                                               verification=verification, entry_result={
            "bundle_sha256": "fixture-bundle", "file_hash_verified": False,
            "verification": verification})
    assert truncations == ([1] if verification == 'audit' else [])
    assert (paths.factor_root / 'verification/step10_truncation.json').exists() == (verification == 'audit')
    saved = json.loads((tmp_path / "factor_research/verification/stage2_quality_gate.json").read_text())
    assert saved == report and saved["passed"] is True and saved["failures"] == []
    assert set(saved["checks"]) == {"stage1_entry", "layering_lineage", "pit", "sample_modes",
                                    "truncation", "repeatability", "out_of_sample"}
    assert all(check["passed"] is True for check in saved["checks"].values())
    assert saved["checks"]["out_of_sample"]["formal_oos_factors"] == ["rev_20"]
    admitted = read_stage2_acceptance_metadata(tmp_path)
    assert admitted["passed"] is True and admitted["oos_formal_factors"] == ["rev_20"]
    assert all(admitted["checks"].values())


def test_layering_checks_current_file_schema_and_key(tmp_path, golden_stage2_root):
    with Store(Paths(golden_stage2_root, tmp_path / "middle")) as store:
        artifact = {"l3/factor_value": ["trade_date", "ts_code", "factor_id"]}
        _publish(store, "l3", "factor_value",
                 [{"trade_date": "2020-01-02", "ts_code": "SA001.SZ", "factor_id": "rev_20", "value": 1.0}],
                 ["trade_date", "ts_code", "factor_id"])
        result = check_layering(store, artifact, deep_primary_keys=True)
        assert result["passed"] and result["deep_primary_keys"]
        wrong = check_layering(store, {"l3/factor_value": ["factor_id"]})
        assert not wrong["passed"]
        assert wrong["failures"][0]["check"] == "primary_key"


def test_standard_layering_uses_manifest_hash_without_rehashing(tmp_path, golden_stage2_root, monkeypatch):
    with Store(Paths(golden_stage2_root, tmp_path / "middle")) as store:
        artifact = {"l3/factor_value": ["trade_date", "ts_code", "factor_id"]}
        _publish(store, "l3", "factor_value",
                 [{"trade_date": "2020-01-02", "ts_code": "SA001.SZ", "factor_id": "rev_20", "value": 1.0}],
                 artifact["l3/factor_value"])
        monkeypatch.setattr("core.quality.stage2.stored_artifact_sha256",
                            lambda _path: (_ for _ in ()).throw(AssertionError("unexpected file hash")))
        result = check_layering(store, artifact)
        assert result["passed"] and not result["file_hash_verified"]
        assert result["tables"]["l3/factor_value"]["file_hash_verified"] is False


def test_repeatability_compares_stage1_and_step7_to_9_evidence(tmp_path, golden_stage2_root):
    with Store(Paths(golden_stage2_root, tmp_path / "middle"), stage="stage2") as store:
        stage1_path = store.paths.output("verification", "repeatability.json")
        stage1_path.parent.mkdir(parents=True, exist_ok=True)
        stage1_path.write_text(json.dumps({"differences": []}), encoding="utf-8")
        specs = {"step7": (("_repeat_step7_c", "_repeat_step7_d"),
                           [("l4", name) for name in ("factor_ic_daily", "factor_quantile_return", "factor_summary")]),
                 "step8": (("_repeat_step8_a", "_repeat_step8_b"),
                           [("l4", "factor_correlation"), ("l4", "factor_ic_realized"),
                            ("l4", "factor_composite_weight"), ("l3", "factor_composite_value"),
                            ("l3", "factor_value"), ("l3", "factor_processed")])}
        for _, (roots, artifacts) in specs.items():
            for root in roots:
                for layer, name in artifacts:
                    path = store.paths.factor_root / root / "factor_research" / layer / name / "manifest.json"
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(json.dumps({"rows": 1, "sha256": "same"}), encoding="utf-8")
        for root in ("_repeat_step9_a", "_repeat_step9_b"):
            path = store.paths.factor_root / root / "factor_research" / "l4" / "factor_report" / "manifest.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"files": {}}), encoding="utf-8")
        result = check_repeatability(store, verification="audit")
        assert result["passed"] and len(result["comparisons"]) == 11
        standard = check_repeatability(store)
        assert standard["passed"] and not standard["comparisons"]
        assert not standard["stage2_executed"] and standard["status"] == "stage2_repeat_not_requested"
        path = store.paths.factor_root / "_repeat_step7_d" / "factor_research" / "l4" / "factor_summary" / "manifest.json"
        path.write_text(json.dumps({"rows": 1, "sha256": "different"}), encoding="utf-8")
        assert not check_repeatability(store, verification="audit")["passed"]


def test_stage2_source_architecture_is_isolated():
    assert check_no_raw_access() == []
    assert check_factor_label_isolation() == []


def test_oos_status_reconciles_trials_summary_and_report(tmp_path, golden_stage2_root, monkeypatch):
    with Store(Paths(golden_stage2_root, tmp_path / "middle")) as store:
        monkeypatch.setattr("core.quality.stage2.factor_map",
                            lambda: {"rev_20": {"version": 1}})
        _publish(store, "l4", "factor_summary",
                 [{"factor_id": "rev_20", "period_id": "in_sample"}], ["factor_id", "period_id"])
        append_trial_log(store, [{"factor_id": "rev_20", "factor_version": 1, "oos_accessed": False}])
        store.write_json(("l4", "factor_report", "summary.json"),
                         {"rows": [{"factor_id": "rev_20", "sample_status": "in_sample_only"}]})
        store.write_json(("l4", "factor_report", "manifest.json"), {"sources": {}, "files": {}})
        result = check_oos_status(store)
        assert result["passed"] and result["trial_records"] == 1
        store.write_json(("l4", "factor_report", "summary.json"),
                         {"rows": [{"factor_id": "rev_20", "sample_status": "in_sample_and_out_of_sample"}]})
        assert not check_oos_status(store)["passed"]


def test_pit_label_entry_rules_distinguish_c2c_and_o2o(tmp_path, golden_stage2_root):
    with Store(Paths(golden_stage2_root, tmp_path / "middle")) as store:
        day = date(2020, 1, 2)
        _publish(store, "l1", "financial_available",
                 [{"source_table": "income_vip", "record_id": "1",
                   "effective_ann_date": day, "available_date": day + timedelta(days=1)}],
                 ["source_table", "record_id"])
        _publish(store, "l3", "daily_industry",
                 [{"trade_date": day, "ts_code": "SA001.SZ", "industry_pit_status": "snapshot_after_in_date"}],
                 ["trade_date", "ts_code"])
        _publish(store, "l4", "factor_composite_weight",
                 [{"trade_date": day + timedelta(days=1), "composite_id": "composite_icir_60",
                   "component_id": "rev_20", "last_exit_date": day}],
                 ["trade_date", "composite_id", "component_id"])
        _publish(store, "l4", "factor_ic_realized",
                 [{"signal_date": day, "factor_id": "rev_20", "universe_id": "all_a_ex_st_ipo120_ex_bj",
                   "process_id": "ws_z", "label_id": "ret_o2o_5", "max_exit_date": day + timedelta(days=1)}],
                 ["signal_date", "factor_id", "universe_id", "process_id", "label_id"])

        def label_rows(o2o_entry):
            return [
                {"trade_date": day, "ts_code": "SA001.SZ", "label_id": "ret_c2c_1",
                 "entry_date": day, "exit_date": day + timedelta(days=1), "ret": 0.01,
                 "exception_flag": None, "beyond_data_end": False},
                {"trade_date": day, "ts_code": "SA001.SZ", "label_id": "ret_o2o_1",
                 "entry_date": o2o_entry, "exit_date": day + timedelta(days=2), "ret": 0.01,
                 "exception_flag": None, "beyond_data_end": False},
            ]

        _publish(store, "l3", "forward_return", label_rows(day + timedelta(days=1)),
                 ["trade_date", "ts_code", "label_id"])
        assert check_pit(store)["passed"]
        _publish(store, "l3", "forward_return", label_rows(day), ["trade_date", "ts_code", "label_id"])
        result = check_pit(store)
        assert not result["passed"] and result["observations"]["invalid_actual_interval"] == 1


def test_sample_mode_quality_follows_configuration_and_detects_missing_groups(tmp_path):
    import yaml
    from core.evaluation.builder import evaluate_factors
    from core.quality.stage2 import check_sample_modes
    from test_evaluation import _build_panel_store
    store, config_root = _build_panel_store(tmp_path)
    with store:
        kwargs = dict(factor_ids=['rev_20'], process_ids=['ws_z'], horizons=[1, 5],
                      config_root=config_root)
        evaluate_factors(store, **kwargs)
        assert check_sample_modes(store, config_root)['passed']
        path = config_root / 'factor_research.yaml'
        research = yaml.safe_load(path.read_text())
        research['evaluation']['sample_modes'] = ['theoretical', 'tradable']
        path.write_text(yaml.safe_dump(research))
        assert not check_sample_modes(store, config_root)['passed']
        evaluate_factors(store, **kwargs)
        assert check_sample_modes(store, config_root)['passed']
        research['evaluation']['sample_modes'] = ['theoretical']
        path.write_text(yaml.safe_dump(research))
        gate = check_sample_modes(store, config_root)
        assert gate['passed'] and gate['tables']['factor_ic_daily']['unconfigured'] == ['tradable']
        research['evaluation']['sample_modes'] = ['theoretical', 'tradable']
        path.write_text(yaml.safe_dump(research))
        relation = store.output_relation('l4', 'factor_ic_daily')
        rows = store.rows(f'SELECT * FROM {relation}')
        manifest = json.loads(store.output('l4', 'factor_ic_daily', 'manifest.json').read_text())
        _publish(store, 'l4', 'factor_ic_daily', rows[1:], manifest['primary_key'])
        gate = check_sample_modes(store, config_root)
        assert any(f['check'] == 'missing_sample_mode' for f in gate['failures'])
        evaluate_factors(store, **kwargs)
        relation = store.output_relation('l4', 'factor_quantile_return')
        rows = store.rows(f'SELECT * FROM {relation}')
        manifest = json.loads(store.output('l4', 'factor_quantile_return', 'manifest.json').read_text())
        first = rows[0]
        keys = ['trade_date', 'factor_id', 'universe_id', 'process_id', 'label_id', 'sample_mode', 'segment_id']
        kept = [row for row in rows if any(row[key] != first[key] for key in keys)]
        _publish(store, 'l4', 'factor_quantile_return', kept, manifest['primary_key'])
        gate = check_sample_modes(store, config_root)
        assert any(f['check'] == 'missing_sample_quantiles' for f in gate['failures'])


@pytest.mark.parametrize('failed', [False, True])
def test_central_audit_keeps_evidence_paths_and_fails_closed(tmp_path, golden_stage2_root,
                                                           monkeypatch, failed):
    from core.quality import audit, stage2
    events = []
    def audit_tests():
        saved = json.loads(store.output('verification', 'stage2_quality_gate.json').read_text())
        assert saved['passed'] is True
        events.append('tests')

    monkeypatch.setattr(audit, '_run_audit_tests', audit_tests)

    def truncate(store, dates, factor_ids=None, config_root=None):
        events.append(tuple(factor_ids) if factor_ids is not None else 'all')
        return {'passed': not failed, 'mismatches': ['bad'] if failed else [],
                'compared_values': 2, 'dates': dates}

    monkeypatch.setattr(audit, 'check_truncation_invariance', truncate)
    for name in ('_repeat_step7', '_repeat_step8', '_repeat_step9'):
        monkeypatch.setattr(audit, name, lambda *a, _name=name, **kw: events.append(_name))
    monkeypatch.setattr(audit, 'check_repeatability', lambda *a, **kw: {'passed': True, 'failures': []})

    def quality(store, **kwargs):
        assert kwargs['verification'] == 'audit'
        checks = audit.check_stage2_audit(store, kwargs['truncation_dates'], verification='audit')
        return {'passed': all(check['passed'] for check in checks.values()), 'failures': []}

    monkeypatch.setattr(stage2, 'run_stage2_quality_gate', quality)
    with Store(Paths(golden_stage2_root, tmp_path / 'middle'), stage='stage2') as store:
        store.write_json(('verification', 'stage2_quality_gate.json'), {'passed': True})
        if failed:
            with pytest.raises(ValueError, match='Step 5 truncation failed'):
                audit.run_stage2_audit(store, ['rev_20'], ['composite_equal'])
            assert events == ['tests', ('rev_20',)]
            saved = json.loads(store.output('verification', 'stage2_quality_gate.json').read_text())
            assert saved['passed'] is False and saved['failures']
            assert all('passed' in check for check in saved['checks'].values())
            assert saved['checks']['out_of_sample']['formal_oos_factors'] == []
        else:
            assert audit.run_stage2_audit(store, ['rev_20'], ['composite_equal'])['passed']
            assert events == ['tests', ('rev_20',), ('composite_equal',),
                              '_repeat_step7', '_repeat_step8', '_repeat_step9', 'all']
            for step in (5, 8, 10):
                assert store.output('verification', f'step{step}_truncation.json').is_file()
    assert audit.REPEAT_SPECS['step7'][0] == ('_repeat_step7_c', '_repeat_step7_d')
    assert audit.REPEAT_SPECS['step8'][0] == ('_repeat_step8_a', '_repeat_step8_b')
    assert audit.REPEAT_STEP9_ROOTS == ('_repeat_step9_a', '_repeat_step9_b')


def test_audit_test_failure_invalidates_report_without_poisoning_contract_tests(tmp_path, golden_stage2_root,
                                                                             monkeypatch):
    from core.quality import audit
    with Store(Paths(golden_stage2_root, tmp_path / 'middle'), stage='stage2') as store:
        store.write_json(('verification', 'stage2_quality_gate.json'), {'passed': True})

        def failed_tests():
            saved = json.loads(store.output('verification', 'stage2_quality_gate.json').read_text())
            assert saved['passed'] is True
            raise RuntimeError('audit tests failed')

        monkeypatch.setattr(audit, '_run_audit_tests', failed_tests)
        with pytest.raises(RuntimeError, match='audit tests failed'):
            audit.run_stage2_audit(store, ['rev_20'], ['composite_equal'])
        saved = json.loads(store.output('verification', 'stage2_quality_gate.json').read_text())
        assert saved['passed'] is False and saved['failures']
        assert saved['checks']['out_of_sample'] == {'passed': False, 'formal_oos_factors': []}


def test_audit_without_truncation_dates_is_not_passed(tmp_path, golden_stage2_root):
    from core.quality.audit import check_stage2_audit
    with Store(Paths(golden_stage2_root, tmp_path / 'middle'), stage='stage2') as store:
        standard = check_stage2_audit(store, [])
        assert all(check['passed'] for check in standard.values())
        audited = check_stage2_audit(store, [], verification='audit')
        assert not audited['truncation']['passed'] and not audited['repeatability']['passed']


@pytest.mark.parametrize('failed', [False, True])
def test_audit_test_runner_uses_workspace_temp_and_always_cleans(tmp_path, monkeypatch, failed):
    from pathlib import Path
    import subprocess
    import sys
    from core.quality import audit
    monkeypatch.setattr(audit, 'PROJECT_ROOT', tmp_path)

    def run(command, cwd, check, env):
        assert command[:3] == [sys.executable, '-m', 'pytest']
        assert command[3:6] == ['-q', '-p', 'no:cacheprovider']
        assert cwd == tmp_path and check
        temporary = Path(env['TMPDIR'])
        assert temporary.parent == tmp_path / '.pytest_verify'
        assert command[-1] == '--basetemp=' + str(temporary / 't')
        (temporary / 'result').write_text('temporary evidence')
        if failed:
            raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(audit.subprocess, 'run', run)
    if failed:
        with pytest.raises(subprocess.CalledProcessError):
            audit._run_audit_tests()
    else:
        audit._run_audit_tests()
    assert not (tmp_path / '.pytest_verify').exists()
