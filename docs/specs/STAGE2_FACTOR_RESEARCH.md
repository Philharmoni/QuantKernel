# Stage 2 因子研究技术规范

## 1. 目标与边界

Stage 2 研究“因子在历史截面上是否具有预测能力”，输出因子值、IC、分组收益和相关统计证据。

它不直接决定持仓，不把理论多空收益当作可交易收益，也不提供实盘能力。完整组合、执行和账户回测属于 Stage 3。

## 2. 标准研究流程

```text
编写因子 compute.py → 计算并保存实验 → 隔离评价 → 审核入库 → 正式重建
```

- 因子源码：`research/factors/<factor_id>/compute.py`。
- 实验产物：`factor_research/experiments/<factor_id>/<experiment_id>/`。
- 正式因子定义：`configs/factor_registry.yaml`。
- 正式批处理：`scripts/build_stage2.py`。

新因子无需提前进入正式注册表。源码中的 `SPEC` 是机器可读契约，推荐通过 `core.factor.api.make_spec()` 构造；`description` 只是人类可读的定义与计算说明，真正计算由 `compute()` 完成。

## 3. 因子值契约

`compute()` 返回可由 DuckDB 查询的 relation，至少包含 `trade_date`、`ts_code`、`factor_id`、`value`。自定义计算可先在 pandas DataFrame 中完成，再通过 `core.factor.api.factor_result()` 接回框架；`output_frame()` 和 `relation_frame()` 负责公共读取。统一入口补充历史 `stock_name`、校验数据并保存，不要求每个因子重复编写 SQL 或文件逻辑。

每个实验保存一张长表 `factor_values.parquet`，逻辑主键为：

```text
trade_date + ts_code + factor_id
```

实验目录同时保存 `experiment.yaml`、`manifest.json`、代码快照和配置快照。空值、非有限值、重复主键和证据不匹配必须拒绝。新实验的 `snapshot/configs/` 只复制 Stage 1/2 的六个配置：`paths.yaml`、`tushare_tables.yaml`、`data_middle_layer.yaml`、`factor_research.yaml`、`factor_registry.yaml`、`factor_admission.yaml`，不包含 Stage 3 配置。历史快照不回写；实际数据路径仍由本次 profile/环境变量解析，入库仍核对当前准入策略。

## 4. 时点和标签

- 因子在 T 日只能使用当时已经可见的信息：行情/状态日期不晚于 T，财务 `available_date` 不晚于 T。
- 动量等需要精确端点的因子，两个交易日端点都必须存在。
- 主标签为 T+1 开盘到 T+1+h 开盘的复权收益；收盘到收盘标签只作对照。
- 入场受阻、开盘涨停、出场顺延、退市和数据末端必须分别标记，不能删除困难样本或虚构收益。固定异常枚举为 `entry_blocked`、`entry_open_at_up_limit`、`exit_delayed_days`、`delisted_in_window`、`beyond_data_end`，由标签代码生成，不由 `labels.exception_flags` 切换。单列 `exception_flag` 的优先级为数据末端 → 入场受阻 → 退市 → 出场顺延 → 开盘涨停；独立标志列同时保留。
- 当前 horizons 和主评价 horizons 以 `configs/factor_research.yaml` 为准。

日常实验和正式构建只计算本次请求的数据。显式 `--audit` 时，才额外执行截断重算、整包测试和独立重复构建；这些开发验收证据不作为 standard 使用前提。

## 5. 股票池与预处理

默认主股票池为 `all_a_ex_st_ipo120_ex_bj`。自定义池由 Stage 1 发布，评价时通过 `--universe` 指定，并在池内重新预处理。

标准处理顺序：

1. 按股票池和有效值筛选，不用 0 或未来值填补缺失；
2. 固定使用中位数 ± `winsorize_k` × MAD 去极值（默认系数 5；MAD 为绝对离差中位数，不乘 1.4826）；MAD=0 时跳过去极值并记录原因；
3. 固定使用截面 z-score 标准化（总体标准差，ddof=0）；
4. 按需要执行行业哑变量和 `log_circ_mv` 截面 OLS 中性化；
5. 再标准化并记录 `process_id`、覆盖和异常原因。

缺失值固定不填充（`no_fill`），不做前向填充。行业 UNKNOWN 单列，不能用未来行业回填后冒充 PIT。样本不足时按配置留空并记录。

行业状态固定为 `pit_history`、`snapshot_after_in_date`、`snapshot_backfilled`、`unknown`。当前单快照来源只确认 `[in_date, out_date)` 内的归属，入日以前标记 `snapshot_backfilled`，出日及以后为 `unknown`；`pit_history` 留给将来可核验的历史区间，当前不生成。`industry.pit_statuses` 仍供质量门校验枚举；`strict_usable_statuses`、`backfilled_usable_statuses` 与预处理的 `industry_policy` 继续控制使用口径。

**固定基准口径**：自建日收益始终同时生成 `equal_weight` 与 `circ_mv_weight`，使用 T 日成员、T+1 日复权收盘收益；无有效收益的成员既不计作零收益，也不进入市值加权分母。`benchmark.methods` 仍被标定模块读取以列出比较方法；`benchmark.calibration.basis` 仍写入标定报告，当前语义为 `self_built_approximation_not_official_index`。标定方差固定为总体方差（ddof=0），不能以删除断言为由把自建近似基准称为官方指数。

**固定复现语义**：证券截面按 `ts_code` 固定排序；基准聚合使用精确 DECIMAL 求和后转 DOUBLE，避免并行浮点聚合顺序差异。`repeatability.preferred_method=fixed_sort_order` 是保留的说明元数据，没有运行时读取，不是算法开关；`float_tolerance` 仍作为可调容差。

## 6. 评价口径

- **IC**：每日因子值与未来收益的 Pearson 截面相关。
- **RankIC**：每日截面秩相关，并列值使用平均秩。
- **ICIR/RankICIR**：`rank_icir` 为日度 RankIC 均值除以标准差；显著性用 Newey-West t（Bartlett 核，滞后 2h，权重 `1 - lag/(L+1)`；h=1 为普通 t 值）。`annualized_rank_icir = NW t / sqrt(有效 IC 天数 / 252)`，与 NW t 共用长期方差，不再用日度 ICIR × √252（对重叠的 h 日标签会严重高估）。
- **分组评价**：按方向调整后的因子排序分组，使用非重叠持有期和多起点，报告组收益、换手、单调性和多空诊断，以及多头相对超额（`group1_excess_annualized_return`、`group1_excess_sharpe`、`group1_excess_max_drawdown`：G1 相对当日有效样本等权平均的超额，由各组 `n`×`ret` 加权还原等权均值，不新增 `factor_quantile_return` 列，各偏移路径分别计算后取均值）。
- **组绩效**：包括累计/年化收益、Sharpe、最大回撤、Calmar、胜率和盈亏比。
- **相关性**：同口径下面板的相关性用于识别冗余；不同股票池的 z-score 不能直接拼接比较。

评价结果必须区分 `universe_id`、`process_id`、样本模式、horizon、分段和样本内外。分组和多空指标不包含真实交易费用与冲击，不等于账户回测。

**可配置样本口径**：`configs/factor_research.yaml` 的 `evaluation.sample_modes` 默认 `[theoretical]`；需要开盘涨停排除对照时设为 `[theoretical, tradable]`。列表必须非空、无重复、只含这两种口径且包含 `theoretical`；旧配置缺少该键时同样默认理论口径。`tradable` 保持原规则：仅排除 `entry_open_at_up_limit IS TRUE`，未知标记不额外排除，不等同于完整可成交模拟。正式/实验报告、`quick_eval` 和合成训练仍以 `theoretical` 为主，报告没有 tradable 数据时显示“未计算”，不虚构零值。

**完整性与重建**：质量门按配置检查每日 IC、汇总的每个评价键是否齐备，并仅对无排除原因的 IC 截面要求分组收益；不足样本造成的无分组不是缺数。增量遗留的未配置 tradable 行只披露、不作为缺数失败。修改样本口径后须完整重建 Stage 2（不能仅用 `--factors`，否则未选因子保留旧口径）；刷新 `factor_ic_daily`、`factor_quantile_return`、`factor_summary`、研究记录及报告/质量证据。此变化不要求重建 Stage 1 或 Stage 3，正式重建必须由用户执行或授权。

**共享评价输入**：单因子评价在循环前将所需 horizon 的标签、市值和指数成员标记一次性物化为评价区间内的 TEMP 宽表；因子轮次只 JOIN 宽表和日历，随后释放宽表。依赖发布产物的唯一键做透视，不改变缺失值、日内证券排序、IC/分组/汇总算法；`ws_z` 和中性化版本的理论口径逐行绝对误差必须不超过 `1e-12`，由黄金公式夹具及新旧 JOIN 对照守住。

## 7. 输出与研究记录

实验默认评价写入：

```text
<experiment>/evaluation/
```

自定义股票池写入：

```text
<experiment>/evaluations/<universe_id>/
```

主要内容包括：

- `summary.json`：主口径 `metrics`（`ws_z`、全样本、样本内，每个 horizon 一行并按数值排序）、覆盖、预处理、相关性，以及 `sections`（IC 衰减、`ws_z` 与行业市值中性两种处理版本对比、分层绩效、年度、市值三分段与指数分段）和 `deciles`（十分组平均收益）；
- `report.md`：复用正式报告的渲染逻辑（`core.evaluation.report.factor_markdown` / `select_factor_sections`），内容与正式因子报告一致，另加十分组平均收益表；覆盖率分母只取实验区间，不用全日历；
- L3 因子值和预处理值；
- L4 每日 IC、分组收益、汇总指标和只增研究日志；
- `manifest.json`：输入、代码、股票池和结果哈希。

默认评价、自定义评价和正式 L3/L4 相互隔离。自定义评价当前不计算正式 peer 相关性；全市场覆盖率报告不能冒充池内覆盖率。

## 8. 入库与版本

**Stage 2 入口**：默认只要求 Stage 1 报告 `passed=true`、九张必需表的 manifest 存在，并保留配置中的 `raw_unchanged` 验收证据（供应商输入未被改写，不是算法重算）。不重复核对主键、Schema 或报告与 manifest 的哈希；上游 bundle 继续使用 manifest 身份。文件哈希重算及 `repeatability` 证据只在 audit 模式要求。静态 raw 访问与因子/标签隔离由单元测试覆盖，不绑定文档标题。

**统一质量范围（R2）**：消费 Stage 1 已存准入证据，检查实际产物主键、Schema、行数及 manifest upstream 血缘（增量混合历史引用单独披露），保留 L4 不得声明 raw 来源、PIT 标签区间与非有限/空值原因、行业状态、已兑现 IC/权重的训练截止、sample_mode 覆盖和 OOS 试验账本/报告一致性。Stage 1 派生公式及股票池完整规则在手算黄金夹具上验证，不在入口或统一门禁重新实现；仍要求 Stage 1 保留 UNKNOWN、公告延迟和真实 source/upstream 不变量。移除 Stage 1 的“产物必须匹配当前工作区源码/配置 hash”不会放松实际评价/入库版本核对。

报告继续提供顶层 `passed`、`failures`、`checks`，每个 `checks` 项都含 `passed`；必须保留 `checks.out_of_sample.formal_oos_factors`，供 Stage 3 元数据准入读取。Stage 1/2 CLI 默认 standard，仅用 `--audit` 开启审计，不读取 Stage 3 的验证环境变量，也不暴露 fast 档。Stage 2 正常步骤结束后仅调用一次 `core.quality.audit.run_stage2_audit`，主步骤不穿插 `repeat_step*`；重复构建、比对及 step5/8/10 截断集中在该模块，原 `_repeat_step7_c/d`、`_repeat_step8_a/b`、`_repeat_step9_a/b` 与 `verification/step5_truncation.json`、`step8_truncation.json`、`step10_truncation.json` 路径不变。独立 `check_stage2_quality.py --audit` 只检查已有重复证据并执行截断，不触发重复构建；standard 不重算。实验的审计同样集中调用 helper，不改变版本核对、原子发布、OOS 账本或 manifest 血缘。

`promote_factor.py` 只有在评价证据、源码哈希、上游数据版本和准入策略通过，并显式提供 `--approve` 后才写入正式注册表。

**评价数据版本**：评价的 `manifest.json` 与 `summary.json` 都记录 `upstream`（键为 `layer/name`，值为正式产物 `manifest.json` 文件的 sha256，不是 manifest 内的产物 `sha256` 字段，也不是实验目录内的产物哈希）。范围为 `l1/daily_calendar`、`l1/daily_adjusted_price`、`l1/daily_stock_state`；默认池的 `l2/daily_research_universe`、`l2/research_universe_config`，或自定义池的 `CUSTOM_TABLES`；以及 `l3/daily_industry`、`l3/daily_index_member`、`l3/forward_return`、`l3/factor_value`（正式 `log_circ_mv` 市值来源）。`data_version` 为 `dv_` 加排序后的 `upstream` 经 `json_text` 序列化所得 sha256 的前 16 位。默认池另记录当前评价股票池的 `universe_config_id`；自定义池继续在 manifest 的 `universe` 中记录 `custom_universe_identity`。

**入库版本核对**：`promotion_checks` 重新计算当前正式上游映射。与评价记录不一致时，以 `upstream_changed_after_evaluation` 拒绝入库并列出变化表名；缺少 `upstream` 的旧评价以 `evaluation_upstream_unrecorded` 拒绝，不兼容放行。检查返回 `data_version`、`current_data_version`、`changed_upstream` 与重新评价提示。过时实验必须基于当前输入重新评价；评价目录不可自动覆盖，应显式归档旧评价或创建新实验，不能手工改哈希冒充重新评价。

**入库来源**：`promotion.json` 记录 `experiment_id`、`data_version`、`universe_config_id`，成功后还记录 `provenance`。注册表的新条目保存 `provenance: {experiment_id, data_version, promoted_at_utc}`，作为来源元数据而非计算参数。规范化、序列化与读取必须保留该嵌套字段；已有基线因子缺少 `provenance` 仍可读取，不回填、不改写历史产物。Stage 3 的注册因子覆盖核对仍只比较因子 ID 集合。

注册表以 `factor_id` 为顶层键，每个因子记录版本、类别、输入、定义描述、窗口、方向、生效日和 PIT 说明。当前只允许新增 ID；相同 ID 即使提高版本也会拒绝，不能靠手工删除旧条目绕过版本管理。仅支持 `factor_id` 顶层映射与 `description` 字段；旧 `factors:` 列表、`formula` 和 `unit` 字段明确拒绝，不再迁移。历史实验文件不被改写。

入库只更新定义，不复制实验结果到正式 L3/L4。正式产物由 `build_stage2.py` 使用同一逐因子源码重建。

**增量重建**：`build_stage2.py --factors X,Y` 只重算、预处理并评价指定的基础因子（`factor_value`、`factor_processed`、评价表按 `factor_id` 合并，其余因子分区保持不变）；合成因子、相关性、报告与统一质量门始终基于完整因子库重建。该模式不重建参考数据、标签和基准，也不能与 `--audit` 同用（审计要求完整独立重建）。

**合成单次构建与血缘**：step08 只执行一次 `build_composite_factors`；实现 IC 的同一标签在组件循环前一次性物化，仍只使用样本内且 `max_exit_date < T` 的观测训练滚动权重。合成值预处理和评价完成后，`refresh_composite_lineage` 仅更新本次四个产物（`factor_ic_realized`、`factor_composite_weight`、`factor_composite_value`、`factor_value`）manifest 中已有的合并预处理面板及本次合成产物哈希，不新增评价表的反向依赖，不重算权重、不重写 parquet。其他血缘失配或目标产物哈希变化须拒绝；该函数不能用作通用过期产物修复。基础组件行必须保持不变，权重及合成值用旧路径 SHA 对照验证一致。

**分区合并约束**：合并既有因子分区与新计算结果时，统一使用 `UNION ALL BY NAME`（或显式指定相同列顺序），禁止对两侧 `SELECT *` 直接按位置合并。Hive 读取会把 `factor_id` 分区列追加到末尾，按位置合并可能把因子值误当作分区 ID。基础因子、预处理、合成因子与评价表的合并都必须覆盖真实 `stage="stage2"` 分区模式回归，核对未选因子的行数与数值保持不变。

**固定规则与配置哈希保留**：固定方法由代码及本规范定义，不再断言说明性配置只能等于一个值；这不新增算法切换能力，也不放松 horizons、出场顺延上限、窗口、阈值、行业使用口径等可调参数的类型和范围校验。以下 `factor_research.yaml` 键全部保留：

| 键 | 运行时用途 |
|---|---|
| `preprocessing.winsorize_method`、`standardize`、`winsorize_zero_mad`、`missing_policy` | 固定规则说明；移除单值断言，不再读取 |
| `labels.exception_flags` | 固定输出枚举说明；移除单值断言，不再读取 |
| `industry.pit_statuses` | 行业构建器不再读取或断言；质量门仍读取并检查合法状态 |
| `benchmark.methods` | 收益构建器不再读取或断言；标定模块仍读取 |
| `benchmark.calibration.basis` | 不再断言；仍写入标定报告 |
| `benchmark.calibration.variance_ddof` | 固定总体方差说明；移除单值断言，不再读取 |
| `repeatability.preferred_method` | 无运行时读取的复现说明元数据 |

Stage 2 质量门和正式因子报告将**完整** `factor_research.yaml` 的解析内容与因子注册表一起哈希，形成 `research_registry_sha256`（分别见 `core.quality.stage2`、`core.evaluation.report`）。即使某键只剩说明用途，删除它仍会改变已有身份，因此本轮不删键、不改值，不过滤哈希输入，也不改写正式报告/manifest 或实验快照。Stage 1 的完整规则哈希及股票池 `config_id` 同样保持原输入。源码修改会改变 `code_hash`；不把“配置身份未变”误称为“所有版本哈希未变”，不修改 Stage 3 历史保护清单。

**改公式的版本规则**：
- 已入库因子改公式（`compute.py` 或其调用的 `core.factor.compute` 公共函数）必须在 `configs/factor_registry.yaml` 中提升该因子的 `version`，同步更新 `description`，并在 `docs/STAGE2_ACCEPTANCE.md` 记录。提升版本后它被视为新的研究对象：OOS 守卫 `guard_oos_access` 允许新版本再正式访问一次锁定 OOS（仍需单独授权），旧版本的试验记录保留；统一质量门要求注册表当前版本在试验日志中有记录，因此升版后必须重建（`--factors` 即可）。
- 想同时保留旧口径时，不要覆盖旧因子：用新 ID（如 `<factor_id>_v2`）走"实验 → 评价 → 入库"流程。`promote_factor.py` 只接受新增 ID，同 ID 一律拒绝。
- 不升版本的公式修改不被工程检查发现，会让旧试验记录与新数值不一致，禁止这样做。
- 改公式会使下游合成因子与 Stage 3 快照过期，需要重新准备 Stage 3 输入。

准入策略见 `configs/factor_admission.yaml`：除样本天数外，默认要求每个主 horizon（5、20）的 RankIC |NW t| ≥ 3（`min_abs_nw_t`）。门槛随试验次数提高：`trial_count_thresholds` 按该 `factor_id` 在全局试验账本中的累计行数取最大匹配档（默认 ≥10 次为 3.5，≥30 次为 4.0）。`promotion_checks` 的结果包含 `trial_count` 与 `required_min_abs_nw_t`。

**`quick_eval`**（`core.factor.api.quick_eval(frame, factor_id, ...)`，实现于 `core.evaluation.quick`）：传入含 `trade_date`、`ts_code`、`value` 的 DataFrame，在内存中返回 h5/h20 的 IC/RankIC、NW t、年化 RankICIR 和十分组平均收益，不落盘。它只读官方前向标签与主股票池，只评价样本内（信号日 ≤ `sample.in_sample_end`，锁定 OOS 的标签不会被读取，也没有开启 OOS 的参数）；使用原始因子值，不做去极值与中性化。只用于研究迭代，不得在 `compute()` 中调用（因子计算不得接触标签）。每次调用同样向全局试验账本追加一行，`source=quick_eval`，`params` 含因子数据指纹。返回结果与账本的 `data_version` 使用同一版本函数，但仅哈希实际读取的 `l2/daily_research_universe`、`l3/forward_return` manifest；注入 Store 时以该 Store 的实际输入路径为准。

**全局试验账本** `factor_research/experiments/trial_ledger.jsonl`：每次实验评价（含自定义股票池，以及后续的 `quick_eval`）追加一行，只增不改。字段：`logged_at_utc`、`factor_id`、`source`（`experiment` / `quick_eval`）、`experiment_id`、`params`、`universe`、`code_sha256`、`data_version`、`h5/h20` 的 `rank_ic` 与 `nw_t`。它与各实验自己的 `factor_trial_log`（管理 OOS 访问）互相独立。`count_trials` 始终按 `factor_id` 统计所有版本的全部试验；`data_version` 仅区分输入版本，不减少计数、不放松多重检验门槛。旧账本行缺少版本仍可读取，不回写历史记录。

**过时实验清理边界**：仅在确认实验没有文档、配置、测试或全局账本引用后，才可显式清理无研究价值的冒烟实验；真实研究试验与账本不得通过删除隐藏失败或减少累计次数。删除仅限实验目录，须核对正式 L3/L4 的 manifest 与抽样文件哈希未受影响，不因清理重建正式产物，也不触碰 `data/` 或 `.codebuddy/`。

## 9. 样本外与研究纪律

- 默认只研究样本内；2025-01-01 起为锁定样本外。
- 每个因子版本的正式 OOS 必须单独授权，且只能评价一次；看过结果后修改公式或参数必须视为新版本。
- 评价、试用、失败和空结果都保留记录，不能只留下有利试验。
- 人工小样本用于验证公式，真实数据用于检查覆盖和稳定性。

历史验收结果见 `docs/STAGE2_ACCEPTANCE.md`，开放事项见 `docs/TODO.md`。
