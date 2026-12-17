"""Stage 2 one-command orchestration contract and repeat-evidence checks."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

from core.config.paths import PROJECT_ROOT
from core.pipeline.stage2 import PIPELINE_STEPS, run_stage2_pipeline
from core.quality.audit import _compare_manifest_pair


def test_dry_run_covers_build_and_final_gate_without_data_access():
    result = run_stage2_pipeline(profile="does_not_exist", dry_run=True)
    assert result["dry_run"] and result["steps"] == PIPELINE_STEPS
    assert result["steps"][0] == "step00_stage1_admission"
    assert result["steps"][-1] == "step10_raw_unchanged_and_unified_quality"
    assert not {"repeat_step7", "repeat_step8", "repeat_step9"} & set(result["steps"])
    assert result["verification"] == "standard" and not result["audit_complete"]
    audit = run_stage2_pipeline(profile="does_not_exist", dry_run=True, verification="audit")
    assert audit["steps"] == [*PIPELINE_STEPS, "audit"]
    assert not any(step.startswith("repeat_step") for step in audit["steps"])
    assert audit["audit_complete"]
    assert not result["network_downloads"] and not result["out_of_sample_evaluation"]
    with pytest.raises(ValueError, match="record_run"):
        run_stage2_pipeline(record_run="bad/name", dry_run=True)


def test_one_command_dry_run_cli():
    completed = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "build_stage2.py"), "--dry-run"],
        cwd=PROJECT_ROOT, check=True, capture_output=True, text=True)
    payload = json.loads(completed.stdout)
    assert payload["dry_run"] and len(payload["steps"]) == len(PIPELINE_STEPS)


def test_repeat_manifest_comparison_requires_rows_and_sha(tmp_path):
    first, second = tmp_path / "a", tmp_path / "b"
    for root in (first, second):
        path = root / "l4" / "factor_summary"
        path.mkdir(parents=True)
        (path / "manifest.json").write_text(json.dumps({"rows": 10, "sha256": "same"}), encoding="utf-8")
    artifacts = [("l4", "factor_summary")]
    assert _compare_manifest_pair(first, second, artifacts)["l4/factor_summary"]["identical"]
    (second / "l4" / "factor_summary" / "manifest.json").write_text(
        json.dumps({"rows": 10, "sha256": "different"}), encoding="utf-8")
    with pytest.raises(ValueError, match="Repeatability mismatch"):
        _compare_manifest_pair(first, second, artifacts)


def test_incremental_dry_run_skips_reference_steps_and_validates_factors():
    full = run_stage2_pipeline(profile="does_not_exist", dry_run=True)
    partial = run_stage2_pipeline(profile="does_not_exist", dry_run=True, factors=["np_yoy_q", "np_yoy_q", "roe_ttm"])
    assert partial["incremental"] and partial["factors"] == ["np_yoy_q", "roe_ttm"]
    skipped = set(full["steps"]) - set(partial["steps"])
    assert skipped == {"step02_reference_and_membership", "step03_forward_labels",
                       "step04_benchmark_and_calibration"}
    assert "step08_correlation_and_composites" in partial["steps"]
    with pytest.raises(ValueError, match="Unregistered"):
        run_stage2_pipeline(dry_run=True, factors=["no_such_factor"])
    with pytest.raises(ValueError, match="Composite"):
        run_stage2_pipeline(dry_run=True, factors=["composite_equal"])
    with pytest.raises(ValueError, match="audit"):
        run_stage2_pipeline(dry_run=True, factors=["bp"], verification="audit")


def test_incremental_cli_dry_run_and_empty_factor_list():
    script = str(PROJECT_ROOT / "scripts" / "build_stage2.py")
    completed = subprocess.run([sys.executable, script, "--dry-run", "--factors", "bp, ep_ttm"],
                               cwd=PROJECT_ROOT, check=True, capture_output=True, text=True)
    payload = json.loads(completed.stdout)
    assert payload["factors"] == ["bp", "ep_ttm"] and len(payload["steps"]) == len(PIPELINE_STEPS) - 3
    bad = subprocess.run([sys.executable, script, "--dry-run", "--factors", " , "],
                         cwd=PROJECT_ROOT, capture_output=True, text=True)
    assert bad.returncode == 2 and "--factors needs at least one" in bad.stderr


@pytest.mark.parametrize('partial,audit', [(False, False), (True, False), (False, True)])
def test_step08_builds_once_with_current_lineage(tmp_path, monkeypatch, partial, audit):
    from core.pipeline import stage2
    from core.preprocess.panel import build_factor_processed
    from core.quality.stage2 import ARTIFACTS, check_layering
    from test_composite import _build_store
    store, config_root = _build_store(tmp_path, 'stage2')
    paths = store.paths
    if partial:
        stage2.evaluate_factors(store, factor_ids=['rev_20', 'vol_20'],
                                horizons=[1], config_root=config_root)
    store.close()
    monkeypatch.setattr(stage2, 'load_paths', lambda profile=None: paths)
    monkeypatch.setattr(stage2, 'check_stage2_entry', lambda *a, **kw: {'passed': True})
    for name in ('build_index_member_available', 'build_index_weight_available',
                 'build_index_daily_available', 'build_daily_industry', 'build_daily_index_member',
                 'build_forward_return', 'build_daily_benchmark_return', 'build_benchmark_calibration',
                 'build_factor_values', 'build_factor_coverage_report', 'build_factor_reports'):
        monkeypatch.setattr(stage2, name, lambda *a, **kw: {})

    def preprocess(store, **kwargs):
        if set(kwargs['factor_ids']) == {'composite_equal', 'composite_icir_60'}:
            return build_factor_processed(store, **kwargs)
        return {}

    monkeypatch.setattr(stage2, 'build_factor_processed', preprocess)
    calls = []
    original = stage2.build_composite_factors

    def composite_build(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(stage2, 'build_composite_factors', composite_build)
    keys = ('l4/factor_ic_realized', 'l4/factor_composite_weight', 'l3/factor_composite_value',
            'l3/factor_value', 'l4/factor_correlation')
    events = []

    def quality(store, **kwargs):
        assert kwargs['verification'] == 'standard'
        events.append('quality')
        return check_layering(store, artifacts={key: ARTIFACTS[key] for key in keys},
                              verification='audit')

    def audit_run(store, *args):
        assert events == ['quality']
        assert store.output('verification', 'stage2_raw_unchanged.json').is_file()
        events.append('audit')
        return {'passed': True}

    monkeypatch.setattr(stage2, 'run_stage2_quality_gate', quality)
    monkeypatch.setattr(stage2, 'run_stage2_audit', audit_run)
    result = stage2.run_stage2_pipeline(config_root=config_root,
                                       factors=['rev_20'] if partial else None,
                                       verification='audit' if audit else 'standard')
    assert result['passed'] and calls == [1]
    assert events == (['quality', 'audit'] if audit else ['quality'])
    assert [step['stage'] for step in result['stages']] == stage2.pipeline_steps(
        'audit' if audit else 'standard', partial)


@pytest.mark.parametrize('script', ['build_stage1.py', 'build_stage2.py', 'check_data_quality.py',
                                   'check_stage2_quality.py', 'run_factor_experiment.py',
                                   'ops/check_stage2_entry.py'])
def test_stage12_cli_exposes_only_audit_switch(script):
    completed = subprocess.run([sys.executable, str(PROJECT_ROOT / 'scripts' / script), '--help'],
                               check=True, capture_output=True, text=True)
    assert '--audit' in completed.stdout and '--verification' not in completed.stdout
    rejected = subprocess.run([sys.executable, str(PROJECT_ROOT / 'scripts' / script),
                               '--verification', 'standard'], capture_output=True, text=True)
    assert rejected.returncode == 2


@pytest.mark.parametrize('environment', ['fast', 'audit', 'invalid'])
def test_stage12_cli_ignores_stage3_verification_environment(monkeypatch, environment):
    monkeypatch.setenv('QUANTKERNEL_VERIFICATION', environment)
    script = str(PROJECT_ROOT / 'scripts/build_stage2.py')
    for flags, mode in (([], 'standard'), (['--audit'], 'audit')):
        completed = subprocess.run([sys.executable, script, '--dry-run', *flags],
                                   check=True, capture_output=True, text=True)
        payload = json.loads(completed.stdout)
        assert payload['verification'] == mode
        assert payload['steps'] == [*PIPELINE_STEPS, *(['audit'] if flags else [])]
    rejected = subprocess.run([sys.executable, script, '--dry-run', '--audit', '--factors', 'bp'],
                               capture_output=True, text=True)
    assert rejected.returncode != 0 and 'audit' in rejected.stderr


def test_stage3_three_modes_and_environment_remain_unchanged(monkeypatch):
    import argparse
    from core.quality.verification import add_verification_argument, verification_mode
    parser = argparse.ArgumentParser()
    add_verification_argument(parser)
    for mode in ('fast', 'standard', 'audit'):
        assert parser.parse_args(['--verification', mode]).verification == mode
        monkeypatch.setenv('QUANTKERNEL_VERIFICATION', mode)
        assert verification_mode(parser.parse_args([]).verification) == mode


def test_stage1_historical_raw_audit_is_opt_in(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(PROJECT_ROOT / 'scripts'))
    from build_stage1 import metadata_signature, raw_unchanged_proof
    from core.config import Paths
    paths = Paths(tmp_path / 'raw', tmp_path / 'middle')
    paths.data_root.mkdir()
    first = {'directories': [], 'files': []}
    second = {'directories': ['new'], 'files': []}
    saved = paths.output('verification', 'local_inventory.json')
    saved.parent.mkdir(parents=True)
    saved.write_text(json.dumps(first))
    current = metadata_signature(second)
    assert raw_unchanged_proof(paths, current, current)['passed']
    assert not raw_unchanged_proof(paths, current, current, audit=True)['passed']
    assert not raw_unchanged_proof(paths, metadata_signature(first), current)['passed']
