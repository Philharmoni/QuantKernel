"""计算单个因子并自动归档实验证据，不执行因子评价。

调用示例
--------
在项目根目录运行：

    python scripts/run_factor_experiment.py example_mom_20 --start 20200101 --end 20241231

传入因子参数：

    python scripts/run_factor_experiment.py example_mom_20 --start 20200101 --end 20241231 --param lookback=60

参数说明
--------
factor_id: 因子 ID，对应 research/factors/<factor_id>/compute.py，不是文件路径。
--start/--end: 输出与后续评价的日期闭区间。
--param key=value: 传入 compute() 的 params；只有 compute() 主动读取才会影响计算。
--audit: 默认 standard 单次计算；开启后额外执行截断一致性重算。
--evaluate: 计算后直接做样本内评价（等价于随后运行 evaluate_factor.py）。
--universe: 与 --evaluate 配合，在已构建的自定义股票池中评价；不带 --evaluate 时报错。

输出与后续评价
--------------
计算成功后输出实验目录、行数和 next 命令。本脚本保存 factor_values.parquet，
并生成实验记录、manifest、代码和配置快照。将 Parquet 路径交给 evaluate_factor.py
即可继续评价；加 --evaluate 则一步完成，并输出评价报告路径与累计试验次数。
直接评价：

    python scripts/run_factor_experiment.py example_mom_20 --start 20200101 --end 20241231 --evaluate
    python scripts/run_factor_experiment.py example_mom_20 --start 20200101 --end 20241231 --evaluate --universe my_pool
"""
import argparse
import json
import logging

import yaml

import _bootstrap  # noqa: F401
from core.factor.experiment import run_and_evaluate, run_experiment
from core.factor.ledger import count_trials, ledger_path_for_experiment
from core.quality.audit import add_audit_argument


def main():
    """解析命令行参数，调用统一实验函数并打印下一步评价命令。"""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("factor_id")
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--input-end")
    parser.add_argument("--param", action="append", default=[], help="key=value; value is parsed as YAML")
    parser.add_argument("--note")
    parser.add_argument("--profile")
    parser.add_argument("--evaluate", action="store_true", help="Evaluate right after computing")
    parser.add_argument("--universe", help="With --evaluate: evaluate in an existing custom research universe")
    add_audit_argument(parser)
    args = parser.parse_args()
    if args.universe and not args.evaluate:
        parser.error("--universe requires --evaluate")
    params = {}
    for item in args.param:
        if "=" not in item:
            parser.error("--param must be key=value")
        key, value = item.split("=", 1)
        params[key] = yaml.safe_load(value)
    options = dict(start=args.start, end=args.end, input_end=args.input_end, params=params,
                   note=args.note, verification=("audit" if args.audit else "standard"))
    if not args.evaluate:
        result = run_experiment(args.factor_id, profile=args.profile, **options)
        print(json.dumps({"experiment_id": result["experiment"]["experiment_id"],
                          "root": str(result["root"]), "rows": result["experiment"]["rows"],
                          "next": f"python scripts/evaluate_factor.py {result['root'] / 'factor_values.parquet'}"},
                         ensure_ascii=False, indent=2))
        return
    result, summary = run_and_evaluate(args.factor_id, universe=args.universe,
                                       profile=args.profile, **options)
    root = result["root"]
    evaluation = root / "evaluation" if args.universe is None else root / "evaluations" / args.universe
    print(json.dumps({"experiment_id": result["experiment"]["experiment_id"],
                      "root": str(root), "rows": result["experiment"]["rows"],
                      "universe_id": summary["query_scope"]["universe_id"],
                      "report": str(evaluation / "report.md"),
                      "trial_count": count_trials(ledger_path_for_experiment(root), args.factor_id),
                      "next": "Review report.md; promote with scripts/promote_factor.py after manual approval"},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    raise SystemExit(main())
