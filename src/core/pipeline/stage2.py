"""Canonical, fail-fast Stage 2 rebuild from Stage 1 artifacts through Step 10.

The orchestrator does not download data or touch out-of-sample evaluation. A
standard fresh-device run is self-contained and does not require old verification
directories. Independent repeats, truncation rebuilds, and the full test suite are
reserved for an explicitly requested audit.
"""
import hashlib
import json
import logging
import re
import time

from core.benchmark.calibration import build_benchmark_calibration
from core.benchmark.membership import build_daily_index_member
from core.benchmark.returns import build_daily_benchmark_return
from core.config import load_paths
from core.config.settings import load_settings
from core.data.inventory import inventory
from core.data.store import Store, json_text
from core.evaluation.builder import evaluate_factors
from core.evaluation.composite import build_composite_factors, refresh_composite_lineage
from core.evaluation.correlation import build_factor_correlation
from core.evaluation.report import build_factor_reports
from core.factor.baseline import build_factor_values
from core.factor.entry import check_stage2_entry
from core.factor.registry import factor_map
from core.factor.report import build_factor_coverage_report
from core.industry.pit import build_daily_industry
from core.label.forward import build_forward_return
from core.preprocess.panel import build_factor_processed
from core.quality.audit import run_stage2_audit
from core.quality.stage2 import run_stage2_quality_gate
from core.quality.verification import verification_metadata, verification_mode
from core.reference.market import build_index_daily_available
from core.reference.membership import build_index_member_available, build_index_weight_available


PIPELINE_STEPS = [
    "step00_stage1_admission", "step02_reference_and_membership",
    "step03_forward_labels", "step04_benchmark_and_calibration", "step05_baseline_factors",
    "step06_preprocessing", "step07_single_factor_evaluation",
    "step08_correlation_and_composites", "step09_reports",
    "step10_raw_unchanged_and_unified_quality",
]


PARTIAL_SKIPPED_STEPS = ("step02_reference_and_membership", "step03_forward_labels",
                         "step04_benchmark_and_calibration")


def pipeline_steps(verification="standard", partial=False):
    steps = [step for step in PIPELINE_STEPS if not (partial and step in PARTIAL_SKIPPED_STEPS)]
    if verification_mode(verification) == "audit":
        steps.append("audit")
    return steps


def _metadata_signature(manifest):
    rows = sorted((row["path"], row["size"], row["mtime_ns"]) for row in manifest["files"])
    return {"signature": hashlib.sha256(json_text(
        {"directories": manifest["directories"], "files": rows}).encode("utf-8")).hexdigest(),
        "file_count": len(rows), "total_bytes": sum(row[1] for row in rows)}


def _write_status(paths, config_root, payload):
    with Store(paths, config_root=config_root, stage="stage2") as store:
        store.write_json(("verification", "stage2_build_status.json"), payload)


def resolve_partial_factors(factors, registry):
    """Validate --factors: existing non-composite factor_ids, deduplicated in the given order."""
    selected = list(dict.fromkeys(factors))
    if not selected:
        raise ValueError("--factors needs at least one factor_id")
    unknown = sorted(set(selected) - set(registry))
    if unknown:
        raise ValueError(f"Unregistered factor_ids: {unknown}")
    composites = [factor_id for factor_id in selected if registry[factor_id]["category"] == "composite"]
    if composites:
        raise ValueError(f"Composite factors are always rebuilt with their components: {composites}")
    return selected


def run_stage2_pipeline(profile=None, record_run="latest", dry_run=False,
                        deep_primary_keys=False, config_root=None, verification="standard",
                        factors=None) -> dict:
    """factors=None rebuilds everything. With factors, only those baseline factors are
    recomputed, preprocessed and evaluated (merged into the existing artifacts); composites,
    correlations, reports and the quality gate are always rebuilt over the full library.
    Reference data, labels and benchmarks are not rebuilt. Incompatible with audit mode."""
    mode = verification_mode(verification)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", record_run):
        raise ValueError("record_run accepts only letters, digits, underscore and hyphen")
    partial = factors is not None
    if partial and mode == "audit":
        raise ValueError("--factors is incremental; use a full rebuild for audit verification")
    if dry_run:
        if partial:
            resolve_partial_factors(factors, factor_map(config_root))
        return {"dry_run": True, "steps": pipeline_steps(mode, partial),
                **({"factors": list(dict.fromkeys(factors)), "incremental": True} if partial else {}),
                "requires": ["raw DATA_ROOT", "passed Stage 1 artifacts"] +
                            (["Python test dependencies"] if mode == "audit" else []),
                "network_downloads": False, "out_of_sample_evaluation": False,
                **verification_metadata(mode)}
    started = time.perf_counter()
    paths = load_paths(profile=profile)
    research = load_settings("factor_research.yaml", config_root)
    registry = factor_map(config_root)
    baseline_ids = [factor_id for factor_id, spec in registry.items() if spec["category"] != "composite"]
    selected_ids = resolve_partial_factors(factors, registry) if partial else baseline_ids
    composite_ids = [factor_id for factor_id, spec in registry.items() if spec["category"] == "composite"]
    truncation_dates = research["quality_gate"]["truncation_dates"]
    logging.info("Checking raw source metadata before Stage 2")
    before = _metadata_signature(inventory(paths.data_root))
    stages, current = [], "initialization"

    def execute(name, action, use_store=True):
        nonlocal current
        current = name
        logging.info("Starting %s", name)
        step_started = time.perf_counter()
        if use_store:
            with Store(paths, config_root=config_root, stage="stage2") as store:
                result = action(store)
        else:
            result = action()
        stages.append({"stage": name, "passed": True, "elapsed_seconds": round(time.perf_counter() - step_started, 3)})
        _write_status(paths, config_root, {"status": "running", "run": record_run, "stages": stages})
        logging.info("Passed %s", name)
        return result

    try:
        _write_status(paths, config_root, {"status": "running", "run": record_run, "stages": stages})
        with Store(paths, config_root=config_root, stage="stage2") as store:
            store.write_json(("verification", "stage2_quality_gate.json"),
                             {"passed": False, "status": "rebuilding", "run": record_run,
                              "failures": [{"check": "rebuild_incomplete", "table": "stage2",
                                            "detail": "rebuild has not passed"}],
                              "checks": {"out_of_sample": {"passed": False, "formal_oos_factors": []}}})
            store.output("verification", "stage2_quality_gate.md").write_text(
                "# Stage 2 数据处理中\n\n当前重建尚未通过统一门禁。\n", encoding="utf-8")
        entry_result = execute("step00_stage1_admission", lambda store: check_stage2_entry(
            store, config_root, verification=mode))

        def references(store):
            build_index_member_available(store)
            build_index_weight_available(store)
            build_index_daily_available(store)
            build_daily_industry(store, config_root=config_root)
            return build_daily_index_member(store, config_root=config_root)
        if not partial:
            execute("step02_reference_and_membership", references)
            execute("step03_forward_labels", lambda store: build_forward_return(store, config_root=config_root))

        def benchmarks(store):
            built = build_daily_benchmark_return(store, config_root=config_root)
            build_benchmark_calibration(store, config_root)
            return built
        if not partial:
            execute("step04_benchmark_and_calibration", benchmarks)

        def baseline(store):
            values = build_factor_values(store, config_root=config_root, factor_ids=selected_ids,
                                         merge_existing=partial)
            build_factor_coverage_report(store, config_root)
            return values
        execute("step05_baseline_factors", baseline)
        execute("step06_preprocessing", lambda store: build_factor_processed(
            store, config_root=config_root, factor_ids=selected_ids, merge_existing=partial))
        execute("step07_single_factor_evaluation", lambda store: evaluate_factors(
            store, factor_ids=selected_ids, config_root=config_root, merge_existing=partial))
        def composites(store):
            values = build_composite_factors(store, config_root=config_root)
            build_factor_processed(store, config_root=config_root,
                                   factor_ids=composite_ids, merge_existing=True)
            evaluate_factors(store, factor_ids=composite_ids, config_root=config_root, merge_existing=True)
            values = refresh_composite_lineage(store, values)
            correlation = build_factor_correlation(store, config_root=config_root)
            return {"correlation": correlation, "factor_value": values["factor_value"]}
        execute("step08_correlation_and_composites", composites)
        def reports(store):
            build_factor_coverage_report(store, config_root)
            return build_factor_reports(store, config_root=config_root)
        execute("step09_reports", reports)
        def final_gate():
            after = _metadata_signature(inventory(paths.data_root))
            proof = {"passed": before == after, "before": before, "after": after,
                     "method": "relative path, file size and mtime_ns; raw files only read"}
            _write_status(paths, config_root, {"status": "running", "run": record_run,
                                               "stages": stages, "raw_proof": proof})
            with Store(paths, config_root=config_root, stage="stage2") as store:
                store.write_json(("verification", "stage2_raw_unchanged.json"), proof)
            if not proof["passed"]:
                raise ValueError("Raw source metadata changed during Stage 2")
            with Store(paths, config_root=config_root, stage="stage2") as store:
                report = run_stage2_quality_gate(
                    store, truncation_dates=truncation_dates,
                    deep_primary_keys=deep_primary_keys, config_root=config_root,
                    verification="standard" if mode == "audit" else mode, entry_result=entry_result)
            if not report["passed"]:
                raise ValueError(f"Unified Stage 2 quality gate failed: {report['failures'][:5]}")
            return report
        execute("step10_raw_unchanged_and_unified_quality", final_gate, use_store=False)
        if mode == "audit":
            execute("audit", lambda store: run_stage2_audit(
                store, baseline_ids, composite_ids, config_root, deep_primary_keys))
        run = {"passed": True, "status": "passed", "run": record_run,
               **({"incremental": True, "factors": selected_ids} if partial else {}),
               "elapsed_seconds": round(time.perf_counter() - started, 3), "stages": stages,
               "raw_signature": before, "out_of_sample_evaluation": False,
               **verification_metadata(mode)}
        _write_status(paths, config_root, run)
        with Store(paths, config_root=config_root, stage="stage2") as store:
            store.write_json(("verification", "runs", f"stage2_{record_run}.json"), run)
        return run
    except Exception as error:
        _write_status(paths, config_root, {"status": "failed", "run": record_run,
                                           "stage": current, "error": str(error), "stages": stages})
        raise
