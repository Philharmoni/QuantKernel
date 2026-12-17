"""One-command Stage 2 rebuild: Step 0-10, repeatability evidence and final gate."""
import argparse
import json
import logging

import _bootstrap  # noqa: F401
from core.pipeline.stage2 import run_stage2_pipeline
from core.quality.audit import add_audit_argument


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile")
    parser.add_argument("--record-run", default="latest",
                        help="Save factor_research/verification/runs/stage2_NAME.json (letters, digits, _ and -)")
    parser.add_argument("--deep-primary-keys", action="store_true",
                        help="Re-scan duplicate/null keys across all artifacts during the final gate")
    parser.add_argument("--factors", help="Comma-separated factor_ids: incrementally rebuild only these "
                                          "baseline factors (composites, correlations, reports and the quality "
                                          "gate are always rebuilt); not allowed with --audit")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print the canonical steps without reading or writing any data")
    add_audit_argument(parser)
    args = parser.parse_args()
    factors = [item.strip() for item in args.factors.split(",") if item.strip()] if args.factors else None
    if args.factors is not None and not factors:
        parser.error("--factors needs at least one factor_id")
    result = run_stage2_pipeline(profile=args.profile, record_run=args.record_run, factors=factors,
                                 dry_run=args.dry_run, deep_primary_keys=args.deep_primary_keys,
                                 verification=("audit" if args.audit else "standard"))
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    if not result.get("passed", result.get("dry_run", False)):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
