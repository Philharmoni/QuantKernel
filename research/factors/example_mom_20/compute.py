"""新因子计算模板：过去 N 个交易日的动量，默认 N=20。

运行示例
--------
在项目根目录执行默认的 20 日动量实验：

    python scripts/run_factor_experiment.py example_mom_20 --start 20200101 --end 20241231

通过 params 改用 60 日窗口：

    python scripts/run_factor_experiment.py example_mom_20 --start 20200101 --end 20241231 --param lookback=60

计算成功后，按终端输出的 next 命令评价，例如：

    python scripts/evaluate_factor.py factor_research/experiments/example_mom_20/<experiment_id>/factor_values.parquet

SPEC 说明
---------
尚未进入正式注册表的新因子必须在源码中提供 SPEC。使用 make_spec() 只需填写业务元数据，
version、valid_from 和通用 PIT 说明会自动补全。factor_id 必须与源码目录名一致。

description 和 pit 是说明文本，不会被当成计算代码执行；真正的公式由 compute() 实现。
修改公式时，应同步更新 compute()、description、版本和相关 PIT 说明。
"""
from core.factor.api import factor_result, make_spec, output_frame


SPEC = make_spec(
    factor_id="example_mom_20",
    category="momentum",
    inputs={"daily_adjusted_price": ["adjusted_close"], "daily_calendar": ["trade_index"]},
    description="adjusted_close(T) / adjusted_close(T-lookback) - 1; default lookback=20",
    lookback=20,
    min_periods="exact_endpoints",
    direction=1,  # 1=预期正向，-1=预期反向，0=暂不预设方向。
    pit="Only adjusted_close observed at the two exact trading-day endpoints is used.",
)


def compute(store, start=None, end=None, input_end=None, spec=None, params=None):
    """计算因子并返回 DuckDB relation/临时视图名称。

    参数：
        store: 已连接正式上游产物的 Store，不直接读取 raw 表。
        start, end: 输出日期闭区间，由 factor_result() 在计算后应用。
        input_end: 所有输入的硬截止日，加载行情和日历时都必须传入。
        spec: 当前模块的 SPEC，或已入库因子的注册信息。
        params: 命令行 --param key=value 形成的字典；只有主动读取才会影响计算。

    返回：
        可供 DuckDB 查询的 relation/临时视图名称，而非 Parquet 文件路径。
        查询结果至少包含 trade_date、ts_code、factor_id、value 四列。

    保存由统一实验入口完成：补充 stock_name、校验数据、写出 Parquet，并生成
    experiment.yaml、manifest.json、代码快照和配置快照。本函数不导入收益标签。
    """
    options = params or {}
    lookback = int(options.get("lookback", SPEC["lookback"]))
    if lookback < 1:
        raise ValueError("lookback must be a positive integer")

    # 加载全部所需历史，start 只限制最终输出，避免样本期初缺少预热数据。
    prices = output_frame(
        store, "l1", "daily_adjusted_price",
        columns=["trade_date", "ts_code", "adjusted_close"], end=end, input_end=input_end)
    calendar = output_frame(
        store, "l1", "daily_calendar",
        columns=["trade_date", "trade_index"], end=end, input_end=input_end)
    frame = prices.merge(calendar, on="trade_date", how="inner", validate="many_to_one")

    # 按交易日序号寻找精确的历史端点，不使用会压缩停牌日的 groupby.shift()。
    frame["base_index"] = frame["trade_index"] - lookback
    base = frame[["ts_code", "trade_index", "adjusted_close"]].rename(
        columns={"trade_index": "base_index", "adjusted_close": "base_close"})
    frame = frame.merge(base, on=["ts_code", "base_index"], how="inner", validate="one_to_one")
    frame["value"] = frame["adjusted_close"] / frame["base_close"] - 1
    return factor_result(store, frame, SPEC["factor_id"], start=start, end=end)
