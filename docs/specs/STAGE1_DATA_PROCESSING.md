# Stage 1 数据处理技术规范

## 1. 目标与边界

Stage 1 把 TuShare 原始数据转换成可复用、可追溯、尽量符合历史时点（PIT）的研究数据。

它负责日历、行情、证券状态、交易状态、财务和研究股票池；不负责因子公式、收益评价、策略信号或交易回测。

## 2. 数据和目录

- `data/`：原始供应商数据，只读，不覆盖、不改名、不删除。
- `data_middle/l0/`：原始数据画像和轻量检查。
- `data_middle/l1/`：标准行情、状态与财务数据。
- `data_middle/l2/`：研究股票池和质量报告。
- `verification/stage1/`：本次构建和质量证据；独立重复性证据只在显式 `audit` 时要求。

代码不得写死某台机器的绝对路径，路径由 `configs/paths.yaml` 和 profile 决定。

## 3. 分层产物

| 层 | 主要产物 | 作用 |
|---|---|---|
| L0 | `source_profile`、`source_reconciliation` | 记录来源、字段、行数、范围、主键和文件哈希 |
| L1 | `daily_calendar` | 统一交易日及前后交易日关系 |
| L1 | `daily_adjusted_price` | 原价、复权因子、复权价格和日收益 |
| L1 | `daily_stock_state` | 历史名称、ST、上市退市和板块状态 |
| L1 | `daily_trade_status` | 停牌、限价和买卖可行性 |
| L1 | `financial_available` | 按可见日期排列的财务记录 |
| L1 | `quarterly_financial`、`ttm_financial` | 单季和滚动四季度财务数据 |
| L2 | `daily_research_universe` | 默认每日研究股票池 |
| L2 | `custom_research_universe` | 自定义每日研究股票池 |
| L2 | `data_quality_report` | 统一质量检查结果 |

每张正式表都有明确主键、Parquet 数据文件和 `manifest.json`。manifest 记录 Schema、行数、主键、配置、代码、上游和文件哈希。

## 4. 历史时点规则

### 日历与行情

- 日历保留供应商 `trade_cal` 的日期合法性、重复冲突、开市标记与自然日完整性校验；读取已发布日历不再复查自身生成的前后链接、序号和逐行边界一致性。运行时越界仍抛出 `CalendarRangeError`，链接及边界由黄金夹具验证。
- 滚动窗口按交易日序号，不按文件行数，也不能跳过缺行情日期后“偷连”。
- 原价保持供应商原值；复权价格固定使用 `raw_price × 当日 adj_factor`（`raw_times_adj_factor`），不使用供应商前复权/后复权序列。
- 收益率使用相邻有效复权收盘价；跨停牌区间必须按既定规则保留或标记，不能静默当作没有变化。
- 原始行情、复权因子和衍生价格分列保存，不能混用。

### 证券身份

- 股票是否 ST、是否上市、是否退市，必须按当日历史状态判断，不能用当前名单回填历史。
- `stock_name` 是展示字段，关联键使用 `trade_date + ts_code`。
- 历史名称固定来自 `namechange`，区间为 `[start_date, end_date]` 双端包含，空结束日期表示持续有效。名称转大写后含 `ST` 即为 ST、含 `*ST` 即为 *ST；不使用当前名称回填。
- 重叠区间只在该标志的所有覆盖名称判断一致时输出布尔值，否则为 NULL 并披露歧义；没有覆盖区间时为 NULL 并标记 `namechange_uncovered`。无法确认的 ST、板块、换码或整理期状态保持 UNKNOWN/NULL，不猜造。
- 退市整理期 `is_delisting_period` 按历史简称判定：以"退市"开头或以"退"结尾（规则 `name_prefix_tuishi_or_suffix_tui`）。它与 ST 共用名称区间和冲突规则：区间空洞或重叠冲突时为 NULL，不从 `delist_date` 倒推。

### 财务 PIT

- 只有公告日期而没有可靠时刻时，固定取 `ann_date` 与 `f_ann_date` 的较晚日期，其后的下一交易日才可用。
- 研究日 T 只能使用 `available_date <= T` 的记录。
- 版本身份固定为来源表名与完整原始记录的哈希；相同记录合并但保留所有来源位置与次数。公告非法的记录保留原始信息，不进入可见集合。
- 同报告期多版本全部保留；同有效公告日的指标冲突保留 NULL 与歧义原因，`update_flag` 不用于打破平局，不能简单取最后一条或回填未来值。
- 单季/TTM 固定只从 `report_type='1'` 的累计指标派生；`financial_available` 仍保留全部报告类型。Q1 取累计值，其他季度与同年上一季累计值差分；TTM 由四个连续有效单季组成。所需季度不齐时结果为空并说明原因。

## 5. 交易状态

- 停牌、无行情、上市前和退市后不能被默认为正常可交易。
- 涨跌停使用逐日真实限价；缺失或占位值表示未知，不按固定百分比补造。
- 事实字段与规则字段分开：先保存价格、限价和状态，再派生 `can_buy`、`can_sell`。
- 未知必须保留为未知。日级收盘或全天信息不能被解释为当日开盘前已知。
- 无效限价行固定排除出方向判断并写入诊断；日期、代码或主键非法仍拒绝。日内停牌固定保守禁止买卖，并以 `INTRADAY_SUSPENSION` 标明原因，不能声称全天不可成交。

参考源主键固定为：`index_member_all` 的 `(ts_code, l1_code, in_date)`、`index_weight` 的 `(index_code, con_code, trade_date)`、`index_daily` 的 `(ts_code, trade_date)`。构建器直接按这些主键校验重复并发布；删除配置单值断言不删除任何原始数据主键、日期、数值校验。

## 6. 研究股票池

默认股票池包括 `all_a`、`all_a_ex_st`、`all_a_ex_st_ipo120`、`all_a_ex_st_ipo120_ex_bj`，按每日状态生成，不能按今天的股票名单过滤历史。

所有 `ex_st` 股票池同时排除退市整理期，排除原因依次判定：`EXCLUDED_ST` → `ST_STATUS_UNKNOWN` → `EXCLUDED_DELISTING_PERIOD` → `DELISTING_PERIOD_UNKNOWN` → 上市年龄。两种 `*_UNKNOWN` 的 `is_in_universe` 为 NULL，不当作在池或不在池。`all_a` 仍保留整理期证券日，以保持身份样本完整。

自定义股票池使用每日成员关系，至少包含 `trade_date`、`ts_code`。通用构建器补充历史 `stock_name`，并输出 `universe_id`、`is_in_universe`、Parquet 和 manifest。

自定义池可由文件或同一 DuckDB 连接中的 relation 构建。同 ID、同内容可重复构建；内容变化必须使用新 ID，不能静默改写历史口径。

## 7. 质量与复现

Stage 1 构建及质量 CLI 默认 `standard`，通过 `--audit` 开启审计；不再提供三档命令行参数，也不读取 Stage 3 的验证环境变量。例如 `python scripts/build_stage1.py --audit --record-run audit`、`python scripts/check_data_quality.py --l0-scope full --audit`。构建内历史原始数据签名审计集中在 `raw_unchanged_proof`，仍写入原 `verification/raw_unchanged.json`，不移动历史证据。Stage 3 的三档定义和命令不变。

- 原始数据只读，派生表主键唯一，Schema 和日期范围符合契约。
- 财务可见日必须是有效公告日之后的首个交易日；源记录/季度版本不得引用未来或已被更新可见版本替代的记录，同公告并列源不能静默丢弃。
- 构建时质量门保留不变量和原始数据校验：主键/Schema/manifest 行数与实际文件完整性、真实 upstream 血缘、原始报价及财务记录保真/守恒、日历及身份网格覆盖、历史 UNKNOWN 与真实名称来源、方向交易约束、季度期序和 TTM 四期血缘、股票池入池资格及原因。
- 不在构建时复刻复权、收益、namechange 状态推导、涨跌停方向、季度来源期序重造/最新版本重选、累计差分、TTM 求和或股票池完整规则；这些派生规则由人工黄金夹具的固定期望验证。金额或完整规则的任意错误不再保证被性质门禁发现，不能以门禁通过替代黄金测试。
- manifest 的生成代码/配置身份继续保留；既有产物不因当前工作区代码/配置 hash 改变而自动失效。实际 upstream、源记录、文件内容身份变化仍须拒绝；实际实验评价与入库版本核对不受此简化影响。
- 全量真实数据用于发现覆盖和异常，人工小样本用于核对公式与边界。
- 同一输入、配置和代码的独立构建必须语义一致；差异按表、主键和字段定位。
- 失败或中间临时文件不能成为正式产物。
- Stage 1 不读取前向收益标签，也不以未来数据修正历史状态。

**固定规则与配置哈希保留**：上述固定规则由实现与本规范定义，不再用单值断言防止配置被改错，也不把它们作为运行时算法开关。以下 `data_middle_layer.yaml` 键虽然不再被构建器读取，仍全部原样保留：

- `historical_status.name_source`、`st_name_rule`、`star_st_name_rule`、`delisting_period_name_rule`、`interval_semantics`、`overlap_policy`、`uncovered_policy`；
- `financial.announcement_rule`、`version_identity`、`invalid_announcement_policy`、`missing_quarter_policy`、`same_effective_date_metric_conflict_policy`、`update_flag_is_tiebreaker`、`report_types`；
- `price_adjustment`、`trade_status.limit_price_policy`、`trade_status.intraday_suspension_policy`；
- `reference_membership.index_member_key`、`reference_membership.index_weight_key`、`reference_market.index_daily_key`。

`Store.config_hash` 哈希的是完整表配置与完整 `rules`（`core.data.store`），不是只哈希运行时读取的键；删除任何上述键都会改变现有 manifest 的配置身份。`core.universe.research` 的 `config_id` 还直接哈希 `rule` 与适用的 `capabilities.historical_st` 等 payload，因此本轮不删改 `data_middle_layer.yaml` 的任何键，也不调整 universe payload/哈希算法。股票池规则、累计指标字段清单、覆盖范围、完整性布尔声明和其他真正可调参数仍保留，原有类型、范围与源数据校验不变。代码改动正常改变 `code_hash`，不因此重建或改写正式产物。

## 8. 当前边界与验收记录

数据覆盖、缺失源和 UNKNOWN 口径见 `docs/DATA_SOURCE_NOTES.md`。历史构建和验收摘要见 `docs/STAGE1_ACCEPTANCE.md`，未完成或条件任务见 `docs/TODO.md`。这些记录不改变本规范的基本只读、PIT 和可追溯原则。
