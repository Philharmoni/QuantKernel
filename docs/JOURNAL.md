# QuantKernel 开发与改进日志

> 本文只记录重要架构调整、研究能力变化和阶段结论，不记录每次实验、回测或普通代码修改。当前技术规则见 `specs/`，历史验收见 `STAGE*_ACCEPTANCE.md`，当前待办见 `TODO.md`。新内容按时间倒序添加。

## 第六部分：Stage 1/2 去除过度防御

**时间：2026-12-10**

### 1. 实施结果（R3 → R6 → R7 → R1 → R5 → R2 → R4）

| 项 | 结果 |
|---|---|
| R3 文档与架构 | 删除质量门对验收文档 Step 标题的绑定；raw 访问及因子/标签隔离改由单元测试扫描。统一报告不再含 `architecture`、`documentation`。相关测试 38 项通过。 |
| R6 注册表 | 删除顶层 `factors:` 列表及 `formula`/`unit` 迁移，旧格式明确拒绝，保留新格式扩展及来源元数据。旧兼容测试改为拒绝测试，数量不减；相关测试 44 项通过。 |
| R7 日历 | 删除已发布日历的交换所/逐行边界/链接序号复查；保留供应商日期、重复冲突、开市标记、自然日完整性和运行时越界。日历及下游 67 项测试通过。 |
| R1 单值断言 | 逐键检查引用和身份哈希，删除固定规则的断言及无用读取。完整 `rules` 参与 `Store.config_hash`，股票池 payload 含 `rule/historical_st`，完整研究配置也进入研究身份，因此不删 YAML 键，不改 `config_id` 算法；固定语义并入 specs。新增 10 项输出/参数回归，相关 201 项通过。 |
| R5 入口 | 默认仅要求 Stage 1 报告通过、所需 manifest 和配置的 `raw_unchanged` 证据；不重复核对 Schema、主键和报告哈希。实际文件重哈希及重复性证据仅 audit 要求，bundle 仍取 manifest 身份。相关测试 23 项通过。 |
| R2 质量范围 | 动手前分类全部 101 个规则/分支族（不变量 73、重算比对 15、原始数据校验 13；包含观察、审计与动态规则，不等于 SQL 或失败数）。先补 ST/*ST 分歧、价格/事件冲突、季度期序、最新并列源 ID 黄金分支，再逐项迁移 9 个派生重算；保留或改写短不变量、真实记录/版本水位和血缘。相关 228 项通过。 |
| R4 审计收敛 | 六个 Stage 1/2 CLI 仅提供 `--audit`，默认显式 standard，不读取 Stage 3 环境策略。重复构建、证据比对、step5/8/10 截断集中到 `core.quality.audit`；正常步骤完成后只调用一次审计。历史证据名/位置不变。相关 199 项通过，失败报告契约复核 48 项通过。 |

R2 移除/拆分的九项为：`adjustment`、`return_value`、`invented_history`、`limit_direction_from_price_evidence`、`source_periods`、`latest_visible_source_versions`、`cumulative_difference_value`、`quarter_lineage_and_sum`（仅求和）及 `historical_membership`。同规则手算覆盖位于 `test_prices`、`test_stock_state`、`test_trade_status`、`test_financial_quarters`、`test_research_universe`；保留性质/篡改负例位于 `test_quality`。未把任意金额错误都能被性质门发现作为新保证。

另移除既有产物与当前工作区的 `stale_configuration_or_code` 匹配：当前代码变化不代表历史产物无效。先用身份变化回归验证原门禁失败，再移除；生成身份披露、实际 upstream/file 完整性、实验评价→入库数据版本比对全部保留，不修改 manifest 掩盖失配。

### 2. 终验与真实产物质量门

- 最终全量 **483 项通过，203.19 秒**；相对本轮基线 424 项净增 **59 项**，来自 R1 固定规则/可调参数回归及 R2 黄金分支、性质与身份保护、R4 CLI/审计路径与清理保护。旧格式与文档绑定测试改写，未靠删除测试减少数量。此前两次全量为 482 项通过；刷新正式报告后取消 Stage 3 测试对检查数为 8 的硬编码，改为核对必要键、全部 passed 和已删除键不依赖。收尾再补一项审计整包测试失败回归后，最终 483 项完整通过。
- 收尾复核修复审计自检顺序：整包测试期间保留正常流程已通过的 standard 报告，避免先写 `passed=false` 导致 Stage 3 元数据契约自检必然失败；测试结束（包括失败）通过 finally 将审计报告标记未通过，随后仅完整审计通过才重新发布通过报告。新增失败回归及既有成功/截断失败用例验证此顺序和完整失败契约。
- 现有正式产物 `check_data_quality.py --l0-scope full`：**passed=true，0 failures，54.20 秒**。修改前同命令耗时 **58.02 秒**，仅九表 `stale_configuration_or_code` 前存失败；新门禁减少约 **3.82 秒（6.6%）**。这是单次运行对照，且旧扫描失败，不作稳健性能倍数结论。
- `check_stage2_quality.py`：**passed=true，0 failures，3.39 秒**，七项检查全部 passed，`out_of_sample.formal_oos_factors=[]`。前测因 Stage 1 失败而短路，未采集 Stage 2 同口径耗时，不虚构变化。
- Stage 1 **full_phase_passed=false** 继续披露缺源/受限能力，不冒充全阶段能力通过。两道门为 standard；截断/重复为 `not_requested`，未执行正式数据 audit。
- `build_stage2.py --dry-run` 列十个正常步骤；`--dry-run --audit` 追加一个 `audit`，均退出码 0，无 `repeat_step*`，无网络下载或 OOS 评价。dry-run 不代表实际审计执行。
- Stage 3 契约和快照测试包含于刷新报告后的全量测试；`passed`、`failures`、`checks`、每项 `passed`、`checks.out_of_sample.formal_oos_factors` 保留，包括重建/审计失败中的报告。三档模式及 `QUANTKERNEL_VERIFICATION` 定义不改。相关代码无诊断，`git diff --check` 通过。

### 3. 规模、边界与收尾

统计口径：`src/core` 下 calendar、market、financial、reference、universe、industry、benchmark、label、factor、preprocess、evaluation、quality、pipeline、config、data 十五个 Stage 1/2 目录的全部 Python 文件；行数含注释/空行，raise 数为 `\braise\b` 词法出现次数，不含 Stage 3 目录。基线取本轮开始的工作区（含用户已有修改），不是 git HEAD。

| 指标 | 修改前 | 修改后 | 变化 |
|---|---:|---:|---:|
| Python 文件 | 61 | 62 | +1（独立审计模块） |
| 行数 | 7,986 | 7,851 | -135 |
| raise 词法出现次数 | 260 | 236 | -24 |

保留 PIT、UNKNOWN 不猜填、财务公告滞后、OOS 锁定、全局试验账本、临时目录加 `os.replace` 原子发布、实验与入库版本核对、manifest 实际上游血缘及基本供应商校验。没有回退开始前的未提交改动，没有修改 `data/` 或 `.codebuddy/`，没有重建 Stage 1/2/3 正式数据；只运行许可的质量报告脚本，正式数据数值及 Schema 不改。所有测试临时目录位于工作区 `.pytest_verify`，结束删除，未出现本轮沙箱长度超限。

历史 Stage 3 `configs/stage3_*protected_hashes.json` 覆盖部分本轮修改的 core 文件，且此前已有脚本移动/代码失配；后续 Stage 3 audit 可能失败。本轮不改保护清单，不把 standard/单元测试通过称为历史 audit 通过；如需建立新保护基线，须单独决定，不能覆盖旧审计证据。

长期规则已并入两份 Stage 1/2 specs，README 和 TODO 的 Stage 1/2 命令更新为 `--audit`，Stage 3 命令保留。临时 `docs/STAGE12_DEDEFENSE_PLAN.md` 在终验与记录完成后删除，本轮不要求任何正式重建。

## 第五部分：Stage 1/2 精简与提速

**时间：2026-12-10**

### 1. 实施结果（S5 → S6 → S4 → S1 → S2 → S3）

| 项 | 结果 |
|---|---|
| S5 配置注释 | 去掉过时 Step、D7、计划章节编号，保留自解释约定；修改前后所有 YAML 解析数据完全相同。`tushare_tables.yaml` 中被计划称作注释的编号实际属于 `purpose/notes` 字符串值，因此按“不改键和值”约束保留。夹具测试 17 项通过。 |
| S6 实验快照 | 六个 Stage 1/2 配置白名单，不再复制 `strategy_*.yaml`、`stage3_dependencies.yaml`；已追踪 Store、实验评价及 promotion 的真实读取依赖，集合断言和实验/API 20 项测试通过。历史实验不回写。 |
| S4 脚本入口 | 12 个低频脚本移入 `scripts/ops/`，未删除脚本；增加 ops 引导、修复下载脚本根目录、补三个诊断脚本安全参数解析，同步 README、TODO 和测试路径。12 个脚本均从其他工作目录验证 `--help`，相关 16 项测试通过。Stage 3 脚本不动。 |
| S1 单因子评价 | 标签按实际 horizon 一次透视，指数成分和 `log_circ_mv` 一次性物化到区间宽表；因子轮次只读宽表和日历，使用后释放。新旧 JOIN 对照覆盖双因子、`ws_z`/中性化版本、缺失值、单双口径和单文件/Stage 2 分区布局，逐行绝对容差 `1e-12`，原黄金公式夹具保持通过。 |
| S2 合成去重 | step08 去掉第二次完整合成，IC 标签在组件循环前一次物化；合并预处理和评价后，仅刷新四产物已有的预处理面板/本次合成产物血缘，不新增评价表的反向依赖。新旧实现四产物 SHA 完全一致；血缘刷新前后 parquet 字节与 mtime 不变，质量门通过；全量和增量编排均只合成一次。 |
| S3 样本口径 | `evaluation.sample_modes` 默认 `[theoretical]`、可选双口径，拒绝空/重复/未知/缺 theoretical 配置；报告缺 tradable 时显示“未计算”。质量门检查配置要求的 IC/汇总键及有效截面的分组收益，历史额外 tradable 仅披露。单双口径理论数值 `1e-12` 对照通过。 |

日常保留构建、实验和检查入口。移入 ops 的脚本为 `build_l0.py`、`build_l1.py`、`build_l2.py`、`profile_data.py`、`check_profiles.py`、`check_financial_available.py`、`compare_raw_inventory.py`、`capture_local_validation.py`、`download_financial_quarters.py`、`download_missing_data.py`、`compare_stage1_runs.py`、`check_stage2_entry.py`。旧分层功能由统一 Stage 1 流程覆盖，低频单组件入口仍保留；Stage 2 编排引用的是 `core.factor.entry.check_stage2_entry` 函数而非旧脚本路径。

### 2. 验证、耗时与保留边界

- 全量 **424 项测试通过**（基线 406 项，新增 18 项），耗时 **153.02 秒**；诊断检查无错误，差异空白检查通过。S3 收尾相关测试 76 项通过。
- 本轮没有用正式数据做性能实测，不能声称真实提速倍数。旧基线为 `--factors roe_ttm` 1,139 秒（step07 179.1 秒、step08 834.1 秒）；当前只证明重复扫描、重复构建及默认双口径计算已消除，没有新的真实耗时。
- 测试临时目录统一放在工作区 `.pytest_verify` 并在结束后删除。全量测试运行期间另一个审阅命令出现 `sandbox-exec: data object length 92826 exceeds maximum (65535)`；测试自身完整通过并自动清理，随后再次删除临时目录、`pwd` 成功，终端恢复。未绕过沙箱。
- 保留开始前所有未提交改动，不修改 `data/` 或 `.codebuddy/`，不构建任何 Stage 1/2/3 正式产物，不回写旧评价/试验记录。
- 历史 Stage 3 protected-hashes 清单包括旧脚本路径；在本轮开始前，已有 Stage 2 改动已令部分哈希失配。脚本移动又使其中 12 个路径失效；本轮没有更新任何历史保护清单，也不据全量单元测试宣称真实 Stage 3 audit 通过。若后续需要 audit，应单独授权建立新保护基线，不能覆盖旧证据。

### 3. 用户后续重建

样本口径改变会减少正式三张评价表的行数，须完整重建 Stage 2 才生效，同时刷新研究记录、报告与质量证据；只用 `--factors` 会保留未选因子的旧口径。由用户确认后执行，本轮未执行：

```bash
~/miniconda3/envs/quantkernel/bin/python scripts/build_stage2.py --record-run slimming
```

此次变化不要求重建 Stage 1 或 Stage 3。长期规则已并入 `docs/specs/STAGE2_FACTOR_RESEARCH.md`，README 补齐新入口和样本口径；临时执行文档按约定在验证完成后删除。

## 第四部分：因子评价数据版本与过时冒烟实验清理

**时间：2026-12-10**

### 1. 过时冒烟实验清理

- 删除 `factor_research/experiments/rev_20/exp_8e4fbbc790206bb7` 与 `factor_research/experiments/log_total_mv/exp_4fd3453cf6199054` 所在的两个因子实验目录；目录下各只有该实验，未删除正式因子源码或注册表条目。
- 删除前按实验 ID、路径和备注扫描文档、配置、README 与测试：除本轮临时执行文档的清理说明外没有引用；当前全局试验账本不存在，两个旧实验没有账本记录。两者分别备注为“新插件框架真实旧因子冒烟测试”和“新插件框架第二个真实旧因子测试”，各自记录的 9 张上游 manifest 均与正式版本不一致。
- 使用 Python `shutil.rmtree` 删除。159 个文件合计约 7.282 GiB 逻辑大小；存在硬链接，不以此推断实际释放空间。
- 删除前后正式 L3/L4 的 186 个文件大小、修改时间与全部 15 份 manifest 内容保持一致；`factor_value` 汇总哈希与 `rev_20`、`log_total_mv`、`log_circ_mv` 三个分区，以及 `forward_return` 文件哈希均与 manifest 一致。清理后的因子实验及 Stage 3 契约/快照测试 **40 项通过**。

### 2. 评价版本与入库来源

- `evaluate_experiment` 的评价 manifest 与 summary 新增正式上游 manifest 文件哈希映射 `upstream`、稳定的 `dv_<16 位哈希>` 数据版本和默认股票池 `universe_config_id`；自定义股票池保留原有身份记录。市值版本取正式 `factor_value`，不误用实验候选值的 manifest。
- 入库重新核对当前上游；变化时拒绝并列出表名，旧评价缺少 `upstream` 时也拒绝，均提示重新评价。`promotion.json` 与新增注册表条目保留实验 ID、数据版本和入库 UTC 时间来源；已有基线因子无需补填 `provenance`，注册表既有序列化实现能够保留嵌套字典，无需改动。
- 实验评价与 `quick_eval` 的账本记录新增 `data_version`。快速评价仅对实际读取的 `l2/daily_research_universe`、`l3/forward_return` 取 manifest 哈希；注入 Store 时使用该 Store 的实际输入路径，不用无关的默认正式路径冒充版本。全部试验仍按 `factor_id` 累计，换数据版本不重置计数、不放松多重检验门槛。

### 3. 回归验证与边界

- 默认/自定义池完整评价、上游版本变化与旧评价拒绝、注册表嵌套来源回读、来源不是计算参数、跨版本账本计数、Stage 2 dry-run 与 Stage 3 因子集合契约均有回归覆盖。收尾相关测试 **84 项通过**；全量 **406 项测试通过**（基线 398 项，新增 8 项），耗时 151.10 秒。
- 测试统一使用工作区 `.pytest_verify` 作为临时目录，运行后删除；终端可用，未出现沙箱规则长度超限。保留本轮开始前的未提交改动，不修改 `data/`，不重建或改写任何 Stage 1/2/3 正式产物，不回写历史评价或试验账本。
- 长期规则已并入 `docs/specs/STAGE2_FACTOR_RESEARCH.md` 第 8 节，README 实验流程同步说明版本核对。临时执行文档在全部检查通过后删除；本轮无需正式重建。

## 第三部分：正式产物重建、分区合并修复与过时产物清理

**时间：2026-12-09**

### 1. 正式重建与真实数据核验

- 经用户授权完成 Stage 1 重建；刷新 L0 画像后重新构建 L1/L2，修复 `Quality.universe()` 对退市整理期排除与未知状态的核对遗漏。最终 `standard` 构建及支持范围质量检查通过，原始 `data/` 未改变。
- Stage 2 全量构建已完成参考数据、标签、基准、18 个基础因子与单因子评价。合成因子发布时发现按列位置合并的问题，修复后用 `--factors roe_ttm --verification standard --record-run latest` 保留此前已更新的其余因子，并完成合成、相关性、全部报告和统一质量门。最终 20 个注册因子齐备；`factor_value` 为 171,156,865 行、`factor_processed` 为 317,670,530 行，均为 20 个分区；`factor_summary` 为 3,520 行并包含三项多头超额指标。
- 28 个正式表产物的文件哈希与 manifest 一致；四个财务因子的试验日志版本均为 2；年化 RankICIR 与 `NW t / sqrt(有效天数 / 252)` 的不一致数为 0；退市整理期证券日被纳入 `ex_st` 股票池的数量为 0。Stage 1/2 的原始数据未变检查均通过。
- 已生成并激活 Stage 3 样本内输入 `in_sample_13c091dcb9981f6a`：15 张表，截止 2024-12-31，准入通过，全部快照文件哈希核验通过；未生成 OOS 绩效。历史 Stage 3 运行、预注册与收口证据不回写，它们仍绑定历史快照 `in_sample_65efe5cadd765004`，不能冒充新输入上的回测结果。
- 本轮仅完成 `standard` 验证，`audit_complete=false`；未执行新的独立重复审计，也未改写历史 protected-hashes 基线。

### 2. 分区合并与回归覆盖

基础因子、预处理、合成因子和评价表的四处增量合并统一使用 `UNION ALL BY NAME`，避免 Hive 把分区列追加到末尾后，按位置合并将数值误当作 `factor_id` 并产生大量错误目录。回归覆盖单文件与真实 Stage 2 分区模式，核对未选因子的行数和数值保持不变；补充退市整理期确定/未知两种质量检查场景，并隔离冻结契约测试与本地活动快照指针。全量 **398 项测试通过**，耗时 144.13 秒。

### 3. 清理范围与保留边界

- 删除六个旧审计重复构建目录：`factor_research/_repeat_step7_c`、`_repeat_step7_d`、`_repeat_step8_a`、`_repeat_step8_b`、`_repeat_step9_a`、`_repeat_step9_b`。
- 删除无配置或历史运行引用的旧快照 `strategy_research/inputs/in_sample_685b1d80017cd695`、旧缓存 `verification/framework/legacy_data_middle_tmp`、`verification/stage1/tmp` 和空目录 `factor_research/_tmp`。上述 10 个目录合计约 36.462 GiB 的逻辑文件大小；不代表文件系统实际释放量（可能存在硬链接或克隆）。
- 本轮 pytest 临时目录 `.pytest_rebuild_check` 已由用户在终端删除。发布失败产生的 `.factor_value.factor_staging` 已在修复过程中清除；正式发布目录无 `.factor_staging`、`.factor_backup` 或 `.tmp.parquet` 残留。
- 保留当前正式产物、新活动快照、被历史证据引用的旧快照 `in_sample_65efe5cadd765004`、所有历史 Stage 3 runs/verification/preregistration、因子实验及质量审计记录；不删除 `data/` 或 `.codebuddy/`。旧实验的结果属于当时输入，不改写、不按新产物结果解释。
- 改进的长期规则与结论已并入 `docs/specs/`、本日志和 `docs/TODO.md`；临时 `docs/STAGE12_IMPROVEMENT_PLAN.md` 按其收尾约定删除。
- 删除后再次核验：上述旧目录、测试临时目录和计划文档均不存在；28 个正式表与 15 张新快照表的文件哈希仍一致；历史收口索引的 10 组运行 manifest/验证文件与冻结快照 manifest/admission 哈希均保持一致。额外运行清理后的 Stage 3 契约与快照测试，**24 项通过**，测试缓存已清除；相关改动的 `git diff --check` 通过。

## 第二部分：Stage 1/2 口径修正、评价增强与研究效率改进

**时间：2026-12-09**

### 1. Stage 1 退市整理期历史识别与股票池剔除

`daily_stock_state.is_delisting_period` 改为按 `namechange` 历史简称派生（规则 `name_prefix_tuishi_or_suffix_tui`：简称以“退市”开头或以“退”结尾，与 ST 同源、同区间语义；区间空洞或重叠冲突时保持 `NULL`，不从 `delist_date` 倒推）。所有排除 ST 的研究股票池（`ex_st`）同步排除退市整理期（`EXCLUDED_DELISTING_PERIOD`），未知状态标为 `DELISTING_PERIOD_UNKNOWN` 且 `is_in_universe=NULL`。

### 2. 财务成长与质量因子公式修正（`version: 2`）

- `quarterly_yoy_factor`（`rev_yoy_q`、`np_yoy_q`）由 `cur / prev - 1` 改为 `(cur - prev) / abs(prev)`（`prev <> 0`），修正负基期样本亏损收窄被误判为负增长的问题。
- `ttm_balance_factor`（`roa_ttm`、`roe_ttm`）要求分母（总资产/归母净资产）`> 0`，避免负净资产导致符号翻转。
- 四个因子在 `configs/factor_registry.yaml` 中升至 `version: 2`，字段说明统一为 `description`。

### 3. ICIR 年化、Newey-West 滞后与多头相对超额

- `newey_west_t` 的 Bartlett 滞后阶数由 `h - 1` 改为 `2h`（权重 `1 - lag / (L + 1)`，`h=1` 仍为普通 t 值）。
- `annualized_rank_icir` 改为 `NW t / sqrt(有效 IC 天数 / 252)`，与 NW t 共用长期方差，消除对重叠多日标签的年化高估。
- `factor_summary` 与正式/实验报告新增多头组（G1）相对当日有效样本等权均值的超额收益指标（`group1_excess_annualized_return`、`group1_excess_sharpe`、`group1_excess_max_drawdown`）。

### 4. 全局试验账本、动态准入门槛与实验报告增强

- 新增只增不改的全局试验账本 `factor_research/experiments/trial_ledger.jsonl`（`core.factor.ledger`），记录每次实验评价（含自定义股票池）与 `quick_eval` 的累计试验次数及主 horizon 指标。
- `configs/factor_admission.yaml` 默认要求主 horizon（5、20）`|NW t| >= 3.0`，并随该 `factor_id` 的累计试验次数阶梯提高门槛（≥10 次为 3.5，≥30 次为 4.0）；`promotion_checks` 输出 `trial_count` 与生效门槛。
- 实验评价报告复用正式报告渲染逻辑，完整包含 `ws_z` 与 `ws_z_industry_mv_neutral_z` 对比、年度与市值/指数分段、十分组平均收益（horizon 按数值排序且不重复），且实验覆盖率分母仅统计实验区间。

### 5. 研究迭代工作流增强（`--evaluate`、`--factors`、`quick_eval`）

- `scripts/run_factor_experiment.py` 支持 `--evaluate [--universe <id>]`，计算后直接完成隔离评价。
- `scripts/build_stage2.py` 支持 `--factors X,Y` 增量重建指定基础因子并合并现有分区，合成因子、相关性、报告与质量门仍全量重做。
- `core.factor.api.quick_eval()` 支持对内存 DataFrame 直接做严格样本内（`<= in_sample_end`）的 IC/RankIC、NW t 与分组收益评价，不落盘且自动记入全局试验账本。
- 申万历史行业分类补齐登记为 `docs/TODO.md` 的 `S2-02`（`blocked_external_data`）。
- 本组改动完成时，完整回归测试为 **382 项通过**。

## 第一部分：研究流程与工程可用性改进

**时间：2026-11-25 至 2026-11-26**

### 1. 自定义股票池支持文件与内存双输入

`build_custom_research_universe()` 现在既支持 CSV/Parquet 成员文件，也支持同一 DuckDB 连接中尚未落盘的 relation。两种输入共用主键和证券状态校验、历史名称、Parquet 发布、manifest 及不可变 `universe_id`，不再要求先把内存数据保存为中间文件。

文件模式以文件内容哈希识别身份，relation 模式以规范化成员内容摘要识别身份；同 ID 内容变化会被拒绝。

### 2. 文档职责重新划分

删除了实施完成后不再需要的三份 `*_PLAN.md` 和分散的临时改进文档，形成以下长期结构：

- `docs/specs/`：当前有效技术规范；
- `docs/STAGE*_ACCEPTANCE.md`：精简后的历史验收记录；
- `docs/DATA_SOURCE_NOTES.md`：源数据覆盖、异常和处理边界；
- `docs/TODO.md`：当前真实待办；
- `README.md`：GitHub 项目主页、目录结构及研究流程。

三份验收记录由 1,332 行压缩到 263 行。`EXECUTION` 统一更名为 `ACCEPTANCE`，避免被误解为每次研究或回测的自动日志。

### 3. Stage 3 运行契约与 Markdown 解绑

Stage 3 不再读取、哈希或依赖 Markdown 方案文件。新 Step 9/14 证据不再写入计划文档哈希，活动保护清单递归排除 `.md`。

运行是否允许继续由 YAML、策略注册表、输入快照、manifest 和权限配置决定；文档修改不会触发研究契约失败，历史证据不回写。

### 4. 默认使用流程移除开发期重复验收

`standard` 现在面向正常使用和全新设备，不再强制要求：

- Stage 1 二次重建及重复性比较；
- 旧设备或历史 `repeatability.json`；
- Stage 2 构建时运行整包测试；
- 因子和策略的额外截断、双目录或未来扰动重建；
- Stage 3 历史 protected-hashes 基线和旧 repeat 目录。

当前输入、Schema、主键、manifest、PIT、权限、现金/NAV 和账务检查仍然保留。独立重复、截断重算、整包测试及历史保护基线检查统一归入显式 `audit`，不再成为日常使用前提。

### 5. 新设备可以独立解析本次研究身份

Stage 3 输入快照准入后，会原子写入 `strategy_research/inputs/active_input.json`。后续步骤自动使用本次生成的 bundle，不再沿用旧设备的冻结 bundle ID。

预注册改为从本次 Step 7 manifest 解析 `run_hash`。因此，新设备只需代码、依赖和同版原始数据即可建立自己的研究证据链，不需要打开旧设备或复制历史验收目录。

### 6. 三个阶段形成统一的一键重建入口

Stage 1–3 现在均提供统一命名的 Python 入口：

- `scripts/build_stage1.py`
- `scripts/build_stage2.py`
- `scripts/build_stage3.py`

新增的 Stage 3 编排器按依赖顺序执行当前已实现的 R1 构建与检查，支持失败即停、`--dry-run` 和 `--reuse-existing`。Step 10 只执行 R2 负质量门，不运行 R2 回测、Step 11、确认段、正式 OOS 或实盘。

### 7. 阶段结论

- Stage 1 数据处理及 Stage 2 因子研究框架保持可用，custom universe 和独立因子实验能力得到保留。
- Stage 3 R1 维持 `r1_complete_no_champion` 和 `no_champion_no_promotion` 结论，没有因工程改进改变经济评价。
- R2、正式 OOS 和实盘继续阻断，工程可用性改进不等同于权限开放。
- 本组改动完成时，完整回归测试为 **361 项通过**。
