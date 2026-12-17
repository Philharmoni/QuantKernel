"""Opt-in Stage 1/2 CLI policy and Stage 2 research audit evidence.

Normal builds never invoke repeats or truncation rebuilds. The independent
quality CLI can inspect repeat evidence and execute truncation without rebuilding
published artifacts. Evidence paths are shared with the historical audit layout.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

from core.config import Paths
from core.config.paths import PROJECT_ROOT
from core.config.settings import load_settings
from core.data.store import Store, date_sql, qs
from core.evaluation.builder import evaluate_factors
from core.evaluation.composite import build_composite_factors
from core.evaluation.correlation import build_factor_correlation
from core.evaluation.report import build_factor_reports
from core.factor.truncate import check_truncation_invariance
from core.preprocess.panel import build_factor_processed
from core.quality.checks import file_sha256
from core.quality.verification import verification_metadata, verification_mode


def add_audit_argument(parser):
    """Stage 1/2 CLI defaults are explicit, independent of the Stage 3 env policy."""
    parser.add_argument("--audit", action="store_true",
                        help="Run additional research audit checks (default: standard)")


REPEAT_SPECS = {
    "step7": (("_repeat_step7_c", "_repeat_step7_d"),
              [("l4", name) for name in ("factor_ic_daily", "factor_quantile_return", "factor_summary")]),
    "step8": (("_repeat_step8_a", "_repeat_step8_b"),
              [("l4", "factor_correlation"), ("l4", "factor_ic_realized"),
               ("l4", "factor_composite_weight"), ("l3", "factor_composite_value"),
               ("l3", "factor_value"), ("l3", "factor_processed")]),
}
REPEAT_STEP9_ROOTS = ("_repeat_step9_a", "_repeat_step9_b")
_STEP7_REQUIREMENTS = [
    ("l1", "daily_calendar", ()), ("l3", "factor_processed", ()),
    ("l3", "factor_value", ()), ("l3", "forward_return", ()), ("l3", "daily_index_member", ()),
]
_STEP8_REQUIREMENTS = [
    ("l1", "daily_calendar", ()), ("l2", "daily_research_universe", ()),
    ("l3", "factor_processed", ()), ("l3", "factor_value", ()),
    ("l3", "forward_return", ()), ("l3", "daily_industry", ()),
]
_STEP9_REQUIREMENTS = [
    ("l3", "factor_value", ("coverage_report.json",)),
    ("l3", "factor_processed", ("processing_report.json",)),
    ("l4", "factor_ic_daily", ()), ("l4", "factor_quantile_return", ()),
    ("l4", "factor_summary", ()), ("l4", "factor_correlation", ()),
    ("l4", "factor_trial_log", ("trial_log.jsonl",)),
]


def _link_or_copy(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target.unlink()
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)


def _prepare_repeat_paths(paths, root_name, requirements):
    workspace = paths.factor_root / root_name
    repeat = Paths(paths.data_root, workspace / "data_middle", workspace / "factor_research",
                   workspace / "strategy_research", workspace / "verification")
    for layer, name, extras in requirements:
        source_manifest_path = paths.output(layer, name, "manifest.json")
        source_manifest = json.loads(source_manifest_path.read_text(encoding="utf-8"))
        data_files = ["part-00000.parquet"]
        if source_manifest.get("storage_layout") == "factor_id_partitioned_v1":
            data_files = [entry["path"] for entry in source_manifest["partitions"].values()]
        for filename in (*data_files, "manifest.json", *extras):
            source = paths.output(layer, name, filename)
            if not source.is_file():
                raise FileNotFoundError(f"Repeat input is missing: {source}")
            _link_or_copy(source, repeat.output(layer, name, filename))
    return repeat


def _compare_manifest_pair(first, second, artifacts):
    comparisons = {}
    for layer, name in artifacts:
        manifests = [json.loads(root.joinpath(layer, name, "manifest.json").read_text(encoding="utf-8"))
                     for root in (first, second)]
        same = (manifests[0]["rows"] == manifests[1]["rows"]
                and manifests[0]["sha256"] == manifests[1]["sha256"])
        comparisons[f"{layer}/{name}"] = {"rows": manifests[0]["rows"], "identical": same}
        if not same:
            raise ValueError(f"Repeatability mismatch for {layer}/{name}")
    return comparisons


def _repeat_step7(paths, config_root, baseline_ids, start, end):
    roots, artifacts = REPEAT_SPECS["step7"]
    repeat_paths = []
    for root in roots:
        repeat = _prepare_repeat_paths(paths, root, _STEP7_REQUIREMENTS)
        repeat_paths.append(repeat.factor_root)
        with Store(repeat, config_root=config_root, stage="stage2") as store:
            evaluate_factors(store, start=start, end=end, factor_ids=baseline_ids, config_root=config_root)
    return _compare_manifest_pair(*repeat_paths, artifacts)


def _repeat_step8(paths, config_root, start, end, composite_ids):
    roots, artifacts = REPEAT_SPECS["step8"]
    repeat_paths = []
    for root in roots:
        repeat = _prepare_repeat_paths(paths, root, _STEP8_REQUIREMENTS)
        repeat_paths.append(repeat.factor_root)
        with Store(repeat, config_root=config_root, stage="stage2") as store:
            build_factor_correlation(store, start, end, config_root)
            build_composite_factors(store, start, end, config_root=config_root)
            build_factor_processed(store, start, end, config_root, composite_ids, merge_existing=True)
    return _compare_manifest_pair(*repeat_paths, artifacts)


def _repeat_step9(paths, config_root):
    repeat_paths = []
    for root in REPEAT_STEP9_ROOTS:
        repeat = _prepare_repeat_paths(paths, root, _STEP9_REQUIREMENTS)
        repeat_paths.append(repeat.factor_root / "l4" / "factor_report")
        with Store(repeat, config_root=config_root, stage="stage2") as store:
            build_factor_reports(store, config_root=config_root)
    manifests = [json.loads((root / "manifest.json").read_text(encoding="utf-8")) for root in repeat_paths]
    if manifests[0] != manifests[1]:
        raise ValueError("Repeatability mismatch for factor_report manifest")
    for filename, digest in manifests[0]["files"].items():
        for root in repeat_paths:
            actual = hashlib.sha256((root / filename).read_bytes()).hexdigest()
            if actual != digest:
                raise ValueError(f"Repeatability mismatch for factor_report/{filename}")
    return {"files": len(manifests[0]["files"]), "identical": True}


def _failure(check, table, detail):
    return {"check": check, "table": table, "detail": detail}


def check_repeatability(store, verification="standard"):
    mode = verification_mode(verification)
    failures, comparisons = [], {}
    stage1_executed = mode == "audit"
    if stage1_executed:
        stage1_path = store.paths.output("verification", "repeatability.json")
        try:
            stage1 = json.loads(stage1_path.read_text(encoding="utf-8"))
            comparisons["stage1"] = {"differences": stage1["differences"]}
            if stage1["differences"]:
                failures.append(_failure("stage1_repeatability", "verification/stage1/repeatability", stage1["differences"]))
        except Exception as error:
            failures.append(_failure("stage1_repeatability", "verification/stage1/repeatability", str(error)))
    if mode == "audit":
        for step, (roots, artifacts) in REPEAT_SPECS.items():
            for layer, name in artifacts:
                try:
                    manifests = [json.loads(store.paths.factor_root.joinpath(
                        root, "factor_research", layer, name, "manifest.json").read_text()) for root in roots]
                    same = manifests[0]["rows"] == manifests[1]["rows"] and manifests[0]["sha256"] == manifests[1]["sha256"]
                    comparisons[f"{step}/{layer}/{name}"] = {"rows": manifests[0]["rows"], "identical": same}
                    if not same:
                        failures.append(_failure("repeatability", f"{step}/{layer}/{name}", "row or sha mismatch"))
                except Exception as error:
                    failures.append(_failure("repeatability", f"{step}/{layer}/{name}", str(error)))
        try:
            roots = [store.paths.factor_root / name / "factor_research" / "l4" / "factor_report"
                     for name in REPEAT_STEP9_ROOTS]
            manifests = [json.loads((root / "manifest.json").read_text()) for root in roots]
            same = manifests[0] == manifests[1]
            for filename, digest in manifests[0]["files"].items():
                actual = [file_sha256(root / filename) for root in roots]
                same = same and actual == [digest, digest]
            comparisons["step9/factor_report"] = {"files": len(manifests[0]["files"]), "identical": same}
            if not same:
                failures.append(_failure("repeatability", "step9/factor_report", "manifest or file sha mismatch"))
        except Exception as error:
            failures.append(_failure("repeatability", "step9/factor_report", str(error)))
    return {"passed": not failures, "failures": failures, "comparisons": comparisons,
            "stage1_executed": stage1_executed, "stage2_executed": mode == "audit",
            "status": "executed" if mode == "audit" else "stage2_repeat_not_requested",
            **verification_metadata(mode)}


def check_stage2_audit(store, dates, config_root=None, verification="standard"):
    """Quality-only audit: truncation and existing evidence, never independent builds."""
    mode = verification_mode(verification)
    if mode == "audit" and dates:
        truncation = check_truncation_invariance(store, dates, config_root=config_root)
        store.write_json(("verification", "step10_truncation.json"), truncation)
        check = {"passed": truncation["passed"], "failures": [
            _failure("truncation_invariance", "factor_value", truncation["mismatches"][:5])
        ] if not truncation["passed"] else [], "compared_values": truncation["compared_values"],
            "dates": truncation["dates"]}
    elif mode == "audit":
        check = {"passed": False, "failures": [_failure(
            "truncation_invariance", "factor_value", "no truncation date was executed")]}
    else:
        check = {"passed": True, "status": "not_requested", "failures": []}
    return {"truncation": check, "repeatability": check_repeatability(store, verification=mode)}


def _run_audit_tests():
    temporary_root = PROJECT_ROOT / ".pytest_verify"
    temporary_root.mkdir(exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(dir=temporary_root) as temporary:
            subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                            "--basetemp=" + temporary + "/t"], cwd=PROJECT_ROOT, check=True,
                           env={**os.environ, "TMPDIR": temporary})
    finally:
        if not any(temporary_root.iterdir()):
            temporary_root.rmdir()


def run_stage2_audit(store, baseline_ids, composite_ids, config_root=None,
                     deep_primary_keys=False):
    """Run once after all normal pipeline steps, retaining historical evidence paths."""
    from core.quality.stage2 import run_stage2_quality_gate

    try:
        _run_audit_tests()
    finally:
        store.write_json(("verification", "stage2_quality_gate.json"),
                         {"passed": False, "status": "auditing",
                          "failures": [_failure("audit_incomplete", "stage2", "audit has not passed")],
                          "checks": {"out_of_sample": {"passed": False, "formal_oos_factors": []}}})
        store.output("verification", "stage2_quality_gate.md").write_text(
            "# Stage 2 审计中\n\n正常步骤已完成，审计尚未通过。\n", encoding="utf-8")
    research = load_settings("factor_research.yaml", config_root)
    dates = research["quality_gate"]["truncation_dates"]
    start = research["quality_gate"]["bounded_repeat_start"]
    end = research["quality_gate"]["bounded_repeat_end"]
    for step, factor_ids in ((5, baseline_ids), (8, composite_ids)):
        gate = check_truncation_invariance(store, dates, factor_ids, config_root)
        store.write_json(("verification", f"step{step}_truncation.json"), gate)
        if not gate["passed"]:
            raise ValueError(f"Step {step} truncation failed: {gate['mismatches'][:5]}")
    _repeat_step7(store.paths, config_root, baseline_ids, start, end)
    _repeat_step8(store.paths, config_root, start, end, composite_ids)
    _repeat_step9(store.paths, config_root)
    report = run_stage2_quality_gate(store, truncation_dates=dates,
                                    deep_primary_keys=deep_primary_keys,
                                    config_root=config_root, verification="audit")
    if not report["passed"]:
        raise ValueError(f"Unified Stage 2 audit failed: {report['failures'][:5]}")
    return report


def run_experiment_audit(store, module, date, spec, params):
    """Audit one immutable experiment's cutoff against its materialized full result."""
    if not date:
        return {"status": "not_requested", "passed": None}
    truncated = module.compute(store, start=date, end=date, input_end=date, spec=spec, params=params)
    cutoff = date_sql(qs(date))
    mismatches = store.db.execute(f"""SELECT count(*) FROM (
        (SELECT trade_date,ts_code,factor_id,value FROM experiment_full WHERE trade_date={cutoff}
         EXCEPT SELECT trade_date,ts_code,factor_id,value FROM {truncated})
        UNION ALL
        (SELECT trade_date,ts_code,factor_id,value FROM {truncated}
         EXCEPT SELECT trade_date,ts_code,factor_id,value FROM experiment_full WHERE trade_date={cutoff})
    )""").fetchone()[0]
    if mismatches:
        raise ValueError(f"Experiment truncation mismatch: {mismatches}")
    return {"status": "executed", "date": date, "mismatches": mismatches, "passed": True}
