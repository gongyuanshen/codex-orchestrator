# 三重编排器 · Tri Orchestrator

## **⚠️ 此工具主要开发于 Swarm 模式，对于 Boost 和 Teamwork 模式的开发并未经过严格测试。**

Tri Orchestrator 是一个在本机运行的 Codex 多代理编排插件，按三类协作场景分化编排内核：**`$boost`（单目标极速攻坚与反证）**提供 `boost_begin` 一键开局、可选 `Red → Green` 红灯复现基线、`tri-orchestrator-challenge` 多切片只读反证（或双工作区 A/B 择优），并在干净单工作区满足等树证明时免去二次整树终验；**`$teamwork`（契约冻结与波次流水线）**在任务包中冻结锁定决策、禁改只读公共路径与跨模块接口契约，通过 `prepare_wave` 按波次批量建仓派发，并在上游合入后自动将 `wave_handoff_pack` 契约指纹注入下游；**`$swarm`（分频道并行推进）**通过 `#seq` 分频道增量消息板协调多条独立工作线并行实现。所有委派作者均在物理隔离的工作区（Git 本地克隆 / `worktree` 或逐文件复核 SHA-256 的目录快照）中修改代码，独立验收者运行冻结的命令清单并出具盲审回执，多步任务全量合入后统一执行一次整树终验（`run_final`），里程碑进度实时同步至 Codex `update_plan` 并由四组会话钩子防早退与断线恢复。

配套的本机网页控制台（`http://127.0.0.1:18790`）在同一套 v2 四视图与像素龙娘五态角色骨架下，按模式提供首屏专属核心证据卡（`/boost` 的「攻坚与反证证据卡」、`/teamwork` 的 `draft_review` 待确认顶栏与「架构契约与波次门禁卡」、`/swarm` 的多工作线并发卡片与频道动态），并统一提供环形进度与内联展开的验收证据、首屏分文件折叠 Diff 的工作区检查器（合入、A/B 落选与清理前自动归档轻量 Diff 快照，目录清理后仍可复盘变更）、按模式默认定位的关系图，以及带实时消费回执徽章的人工消息与成员控制。

## 安装

需要 Git、uv、Python 3.12 或更高版本，以及支持 `codex plugin`、`multi_agent` 和 `multi_agent_v2` 的 Codex CLI。首次安装执行：

```sh
codex plugin marketplace add gongyuanshen/codex-orchestrator@v1.0.9
codex plugin add tri-orchestrator@tri-orchestrator
codex features enable multi_agent
codex features enable multi_agent_v2
codex plugin list --marketplace tri-orchestrator
codex mcp list
```

最后两条命令分别检查插件和它的工具服务：插件应为 `1.0.9`，`tri_orchestrator` 应为已启用。命令中的 `@v1.0.9` 固定最新发行标签；若要直接跟踪 `main` 分支获取标签之后的最新提交（如 Boost / Teamwork 内核差异化、统一 v2 控制台、工作区 Diff 归档与人工干预重构），去掉 `@v1.0.9`（下方克隆源码时去掉 `--branch v1.0.9`）即可。**打开新的 Codex 会话**使用插件；第一次调用工具时后台会自动启动。

### 可选：安装专用角色模板（6 种）

只装插件也能使用三种模式：没有专用角色时，技能会在派单时给出角色要求。要让 Codex 使用独立的角色配置，从与插件相同标签的**完整仓库源码**运行安装脚本。插件发行 ZIP 和 Python wheel 不包含这些脚本。

```sh
git clone --branch v1.0.9 --depth 1 https://github.com/gongyuanshen/codex-orchestrator.git
cd codex-orchestrator
```

| 平台 | 在源码根目录执行 |
| --- | --- |
| Windows PowerShell | `powershell -ExecutionPolicy Bypass -File scripts/install.ps1 -SkipPluginInstall` |
| macOS / Linux | `bash scripts/install.sh --skip-plugin-install` |

跳过的是**重复登记市场**，不是角色安装，这样能保留前面设置的 GitHub 来源。脚本会备份配置并安装 `interviewer`（澄清需求）、`planner`（划分任务）、`investigator`（只读调查）、`coder`（实现）、`verifier`（独立验收）和 `swarm_worker`（并行实现）。角色写入 `CODEX_HOME/agents/`，`CODEX_HOME` 默认为 `~/.codex`；如果改过同名角色，先比较差异。

**角色种类不等于子代理数量。** 比如，两个独立任务可以分别派给 `coder_a` 和 `coder_b`，两个子代理都用 `coder` 模板。安装模板不会启动子代理；一个会话能同时打开多少个子代理线程，由 [Codex 的并发配置](https://learn.chatgpt.com/docs/agent-configuration/subagents)（`agents.max_concurrent_threads_per_session`，旧名 `agents.max_threads`）决定，不含主线程。安装脚本在并发设置缺失或低于 6 时将它设为 6，已有更高值会保留。

插件有四个生命周期钩子：`SessionStart`、`UserPromptSubmit`、`PostCompact` 和 `Stop`。要使用会话恢复或收尾提醒，先在 Codex 中检查并信任这些钩子。升级后如果显示「已修改」，需要重新确认，不必重装数据库。

## 第一次使用：做一个能核对结果的小任务

在**已有一次提交**的测试仓库中打开新的 Codex 会话，输入：

```text
$boost 新建 hello.txt，文件内容为一行 hello world。只改这一个文件，让独立验收者读取文件并核对内容。
```

打开 `http://127.0.0.1:18790/boost`，选中这轮任务，在「概览」页看三件事：「运行进度」环与关单状态、展开「执行步骤」卡片查看逐条验收标准与验收者实际运行的命令证据、点击成员在右侧「工作区检查器」核对变更文件与分文件 Diff（即使关单后自动清理了工作区目录，仍可查看已归档的合入快照）。目录里出现 `hello.txt` 只说明文件写出来了；有独立验收回执而且协调者已收尾，才算这轮结束。

## 三种模式怎么选

| 情况 | 用法与执行过程 |
| --- | --- |
| 修一个边界清楚或易漏边界的问题，需要独立验收与反证 | **`$boost`**：用 `boost_begin` 一步冻结文件归属与验收条件并开局（简单改动走主会话 Solo，需隔离走单仓委派，存在竞争修法时可选 `bakeoff_variants` 双工作区 A/B 竞速择优）。支持可选先红后绿（`fail_before_fix`）复现基线；独立验收者运行冻结命令清单与 `tri-orchestrator-challenge` 2–3 路只读反证切片（未消项的 `critical` / `high` 反例硬性阻断 `PASS`），不通过交回原作者、仍由原验收者复验。干净单工作区（或 A/B 胜出单仓）合入后满足等树证明（`single_workspace_equivalence_proof`）且无外部漂移时，免去重复的 `request_final_verify` 直接关单。 |
| 多人要一起做，但跨层接口、只读公共边界或文件归属还没定 | **`$teamwork`**：先澄清需求，在任务包中冻结文件归属、验收条件及结构化契约（`locked_decisions`、`non_goals`、`shared_readonly_paths`、`interface_contracts`），需要用户先拍板架构时可设 `status="draft_review"` 确认门（`plan_gate`），派发前自动校验只读路径零冲突与接口提供方/消费方依赖拓扑。同波次并行步骤通过 `prepare_wave` 批量建仓派发；上游波次通过候选验收并正式合入主树后，自动生成带契约文件 SHA-256 指纹的 `wave_handoff_pack` 注入下游作者（单主会话默认 `handoff_required=False`，免去自我 `handoff`），全部波次合入后做一次整树终验（`run_final`）。 |
| 工作已拆清，有几条能独立推进且需要持续交接的工作线 | **`$swarm`**：每位作者只写自己的工作区。结果、阻塞和交接发到带 `#seq` 编号的消息板，聊天里报编号即可。协调者按编号增量查看，收到通过的候选后依次合入，全量合入后再做一次整树终验。 |
| 改一段文档，或几项操作都要写同一台设备、账号、存档 | **用原生 Codex**。对同一资源的写入和验证串行做，不必为了用插件额外开任务。 |

例如，接口还没定，可以输入 `$teamwork 给订单加 CSV 导出，先确认字段和验收样例，再拆分实现。` 如果接口和样例已定、前后端各有独立目录，可以输入 `$swarm 按已定的 CSV 样例并行实现后端导出和前端下载，分别验收后再合入。`

## 四次实测：提示词要写多细，Stop 能拦住什么？

2026-11-24 在 Windows 的 Codex CLI 上实测，使用 Tri Orchestrator v0.6.13、`gpt-6.2-sol`（协调者推理档位为 medium）和隔离的 Git 测试仓库。**在这两组对照里，短提示已经写清目标、改动范围和验收条件；长提示再交代编排流程，最终验收分数没有变化。**

### 测试 1、2：同一任务分别用短、长提示运行

| 测试 | 提示长度（短 / 长） | 人工催办 / Stop 拦截 | 外部功能验收（短 / 长） | 耗时（短 / 长） |
| --- | --- | --- | --- | --- |
| **1 · `$boost` 单步修复**：空订单只导出 CSV 表头，非空行为不变 | 96 / 343 字符 | 均 0 次 / 均 0 次 | 5/5；5/5 | 158.26 / 171.21 秒 |
| **2 · `$teamwork` 三阶段升级**：校验 CSV → 按客户汇总 → 输出 JSON | 735 / 1,083 字符 | 均 0 次 / 均 0 次 | 10/10；10/10 | 732.59 / 790.45 秒 |

第二组对照中，两种提示都完成了 3 个里程碑，各有 9 份独立通过回执，涵盖候选验收、合入后的集成验收及复验（v0.6.13 采用逐步集成验收；v1.0.5 起新建任务默认改为全轮合入后统一做一次整树终验）。长提示实际多用了规划角色，验收者的推理档位也从短版的 medium 变为 high。每种提示各跑一次，两边都开着插件；耗时是单次记录，不是速度基准，也没有和不开插件的结果比较。

### 测试 3：有明确下一步时，Stop 拦住了一次提前结束

重跑同一三阶段任务，让协调者在 C 已通过候选验收、尚未合入时尝试结束。Codex 的会话日志记录了 **一次真实的 Stop 拦截**：宿主提示继续合入 C；协调者在**同一个用户回合**内完成合入、集成验收和收尾，无需用户再发「继续」。最终 **3/3 里程碑完成，外部验收 10/10**。过程中 A 曾有一次候选验收失败，经原作者返工后通过。

### 测试 4：Stop 的三个边界场景

沿用三阶段任务，每个场景只开工 A，以隔离要观察的状态。下表是钩子行为的结果，不代表业务验收通过；三个场景都保留了未完成状态。

| 场景 | 实测结果 |
| --- | --- |
| 作者的命令仍在运行，但一直不返回 | 心跳超时后标记为 `host_unknown`（宿主状态待确认）。Stop 放行，未把超时当成进程死亡，也没有自动重启或换人。 |
| 操作者暂停了作者，需要决定是否恢复 | 暂停生效后标记为 `user_decision`（等待用户决定）。Stop 放行，没有擅自恢复任务。 |
| 同一用户回合内两次提前结束 | 第一次拦截后完成了 A 的合入；第二次仍有明确的集成验收待办，但没有再次拦截，回合结束时集成验收未完成。 |

**使用建议：** 把目标、约束和过关标准写清楚，派单、验收、返工和收尾不必逐条重述。Stop 能在明确可推进时提醒继续，但不是自动重启机制，也不保证一直跑到验收通过。跨用户回合重复拦截的行为未在这组测试中验证。

## 控制台：看进度、查回执、接续中断

**Codex 对话中的原生步骤**：主协调者在启动、恢复、里程碑变化和关单时，读取当前轮次 `board_status(run_id, compact=True)` 的 `native_plan`，调用宿主 `update_plan`。Boost 按实现与独立验收展示，Teamwork 按里程碑展示，Swarm 把并行实现合为一项并列出已提交数。返工可使进度回退；所有工作项完成不等于关单。原生步骤只展示进度，不替代验收回执。宿主没有该工具、协调者暂停或未执行同步时，看板仍是核对依据。

若当前会话没有 `update_plan`，检查 Codex 配置中 `[tools.update_plan]` 的 `enabled = true` 是否生效，并在普通执行模式下复核工具清单。插件不改写这个开关，也不直接控制桌面界面。

三个入口是 `http://127.0.0.1:18790/boost`、`http://127.0.0.1:18790/teamwork`、`http://127.0.0.1:18790/swarm`。它们共用同一后台和数据库，关闭浏览器不影响历史记录。三种模式统一采用「概览 / 消息板 / 成员 / 关系图」四视图布局、浅色/深色主题切换与上左右下四边栏悬停唤出（移开 10 秒自动收起，每边可独立点击「固定」常驻），并内置 7 套配色的像素龙娘角色（协调者佩戴金色小皇冠，支持工作中、待命浮 `Z`、停滞告警、已停灰显与完成五种状态动画，遵守 `prefers-reduced-motion`，可在右上角「更多 → 显示设置」随时切回「首字母」头像）。**控制台和 API 没有登录认证，端口应只对本机开放。**

| 想知道什么 | 在哪里看，如何判断 |
| --- | --- |
| 某项任务在哪个会话？ | 左侧栏按项目、会话、轮次展开，支持按状态（进行中 / 已完结）、工作模式（仅本模式 / 全部工作模式）与来源（桌面端 / CLI）筛选，也能识别尚未发起编排的纯 Codex 对话；`Ctrl+K` 可跨项目搜索。「概览」页顶部目标卡展示模式标签（Boost 标注本地 Solo 或委派执行；Teamwork 展示任务包版本、文件归属覆盖与计划就绪状态条）、主模型及模型分布，顶栏可导出完整 Markdown 或 JSON 复盘报告。 |
| 卡在实现、验收还是等合入？ | 「概览」页展示「进行中」实时步骤列表与「运行进度」环形卡片（展开可查关单状态、本轮集成状态与「已完成 / 接下来」分组）。在「执行步骤 / 分工步骤 / 工作线程」卡片点右侧箭头即可就地展开逐条验收标准（`PASS` / `FAIL` / 待验收）、负责成员与 SHA-256 实测命令证据；底部折叠区「运行详情与高级诊断」保留触发原话、执行目录、原生动作对账及完整流程明细。所有步骤已完成但整轮仍活跃时，应由协调者收尾。 |
| 各模式首屏有哪些专属证据与门禁？ | **`/boost`** 首屏展示**「攻坚与反证证据卡」**：包含 `Red → Green` 复现对照条（修复前失败退出码与回执 vs 修复后通过回执）、`Challenge Findings` 多切片分级反例面板（按 `critical` / `high` / `medium` 展示文件行号、反例输入、「已修复 / 已驳回 / 待消项」徽章与驳回依据）、单仓等树证明徽章，以及启用 `bakeoff` 时的 A/B 双候选对比表（通过项、实测耗时、胜出合入标记与「查看落选归档 Diff」一键入口）。**`/teamwork`** 在 `status="draft_review"` 时于目标卡上方醒目展示「待确认架构契约与文件归属矩阵」确认顶栏，冻结后展示**「架构契约与波次门禁卡」**：包含 `locked_decisions` / `non_goals` 折叠摘要条、跨模块接口契约矩阵（接口签名、`提供方 → 消费方`、契约文件 SHA-256 指纹与「上游合入就绪 / 等待上游合入」状态徽章）、`shared_readonly_paths` 只读零越界徽章及 `Wave 1 → Wave 2 → 整树终验` 波次进度带。历史旧任务无新增元数据时平滑回退既有卡片。 |
| 成员改了哪些文件？清理后还能看吗？ | 点击任意成员打开右侧「工作区检查器」：首屏直接展示工作区状态、快捷操作（打开本地目录、合并冲突预检、复制路径、刷新 Diff、清理已合入工作区）、变更文件状态清单（点击文件名自动定位并展开对应差异块）以及**分文件可折叠彩色 Diff**；模型、线程 ID、Git 分支、测试端口与二级辅助子代理树收折在底部「技术详情与环境」。工作区在合入、A/B 竞速落选（`bakeoff_runner_up`）及清理前会自动持久化轻量 Diff 归档快照，任务收尾删除 `.swarm-workspaces/` 目录后仍可复盘已归档的变更（旧版未留档的历史清理记录会明确提示无归档）。 |
| 如何下发人工消息或紧急暂停成员？ | 底部「发送人工消息」仅在活跃任务显示（切到已完结任务自动隐藏，并按 `run_id` 暂存未发送草稿）。发送目标精简为**「发给协调者」**（默认，由协调者统筹决策并留痕）和**「转达给指定成员」**（单选活跃已绑定成员，进入 `send_message` 转达队列，避免手填 `@` 歧义），展开「高级」可切换频道；发送后消息卡实时展示消费状态徽章（`待协调者处理`、`待转达 @成员`、`转达中`、`已转达`、`协调者已处理`、`转达待核对`、`转达失败`、`任务结束前未处理`）。检查器中的「请求暂停 / 请求结束任务」仅对活跃可控制成员或已有控制记录的成员显示，提交后展示等待协调者轮询计时、恢复说明与执行回执。 |
| 如何找较早的日志或回放协作关系？ | 消息板默认隐藏 `@workflow` 系统流转日志（勾选「显示系统日志」可开启，输入 `#序号` 回车定位时自动显示），`/boost` 消息板隐藏多频道切换条仅保留单流事件时间线，首屏显示本轮最新 100 条，点「加载更早消息」向前翻页；JSON 和 Markdown 导出均包含导出开始时的完整历史、首末序号和条数。「关系图」提供 **Hive**（支持 0.5×–4× 倍速与匀速/按时间间隔回放，当前消息涉及的收发成员同步播放龙娘工作动画）、**Mentions**（`@提及` 与 `@all` 拓扑、辅助子代理节点开关）和**依赖（Dependency DAG）**等视图并支持一键导出高清 PNG：`/boost` 默认打开简洁「执行与反证链路」，`/teamwork` 默认打开 **Dependency DAG** 并高亮当前阻塞下游开工的上游契约节点，`/swarm` 默认打开 **Hive** 视图。 |
| 心跳超时，要重派吗？ | 心跳超时不是进程死亡的证明。先查工作区差异、最后一条消息和 Codex 中原线程的实际状态；原成员空闲时接续原线程。守护进程不会自动重启成员。 |
| 派单响应丢了怎么办？ | `boost_begin` 丢失响应时，按相同的 `(session_id, message_key)` 重新调用即可幂等重放并返回已创建的 `{run_id, packet_version, step, workspace, dispatch_ticket}`，不会重复建轮或重复克隆工作区。常规派单用 `inbox_get` 按原来的轮次、发送者和消息键查回票据：`not_visible_yet` 不表示写入失败；`needs_reconciliation` 表示要核对原线程实际执行情况。无法确认时保留工作区，不另起一轮重复派单。Solo 本地开工没有作者票据，按原 `step_key` 查步骤。 |

看板 API：`GET /api/runs/{run_id}/snapshot` 返回摘要、人工消息状态投影（`human_message_states`）、模式专属只读投影（`boost_evidence`、`packet_contracts`、`wave_handoffs`）和最新消息页，带 `?since_seq=N` 时从 N 之后按正序补读。后续页使用 `/api/runs/{run_id}/messages?since_seq=N&through_seq=M`（M 取该摘要的 `latest_seq`），向前翻页使用 `?before_seq=N`。每页最多 100 条，按 `message_page.has_more` 判断是否继续。序号跨轮次分配，不能用序号差估算条数；看板和导出不更新成员的已读位置。`GET /api/workspaces/{workspace_id}/diff` 在工作区目录存在时返回实时差异（`archived: false`），目录清理或 A/B 落选归档后自动返回已归档快照（`archived: true`、`archive_source` 含合入/清理及 `bakeoff_runner_up`、`captured_at`；旧版未留档记录返回 `archive_missing: true`）。

## 工作区和验收

- **Git 项目**默认本地克隆。作者在分配的分支提交，验收前工作树应保持干净。Git 2.36 及以上可按次选 `git_backend="worktree"`，共享原仓库的 Git 对象；不要在清理过程中改分支或手动搬目录。
- **非 Git 项目**用目录快照。大项目先用 `execution_root` 限定实际要改的子目录，再在该目录放 `.triignore` 排除大文件。默认快照上限 500 MB，超限会拒绝复制。`branch_name=None` 是正常结果，`dirty=true` 表示相对基线有改动，并非合入失败。
- **依赖和环境文件**：`dep_mode="none"` 不准备依赖；`copy` 给工作区独立副本；`fresh_venv_uv` 建新的 Python 环境，不创建 `node_modules`。`link_ro_cache` 是**共享可写**依赖，不要把它当只读隔离。无需额外复制 `.env` 时用布尔值 `copy_env: false`；已提交的文件仍随 Git 检出。
- **验收依据与多切片反证**：原验收者调用 `workflow_verifier_turn(phase="prepare")` 时必须传入实际待验目录的**绝对路径 `cwd`**，冻结候选文件和命令清单并在自己的终端执行 `tri-orchestrator-verify`；提交 `phase="record"` 时，`criteria_results` 每项严格仅含 `{"criterion", "status"}` 两个字段（登记 `PASS`、`FAIL` 或 `NOT_RUN`）。可独立的连续命令用同一 `parallel_group` 和正整数 `max_parallel` 分组；共享设备或运行环境的检查保持串行。缺陷修复可选用 `expectation="fail_before_fix"` 在修复前或独立基线目录采集非 `0` 退出码复现回执（记入 `repro_baseline`，且禁止拿失败基线顶替通过回执），修复后同一命令退出码归 `0` 形成 `Red → Green` 证据链。`$boost` 模式（及其他模式的 `complexity="high"` 步骤）在 `prepare` 时同步生成 `challenge_manifest.json` 与 `challenge_argv_template`（默认含 `spec_and_edge_cases` 与 `regression_and_resource_safety` 等 2–4 路只读切片）；验收者运行 `tri-orchestrator-challenge` 并在 `record` 传入 `challenge_report_file`（校验 `evidence_level="challenge_fanout_v1"`、伴生 `.sha256` 及当前 `artifact_id` 源码绑定），未消项的 `critical` / `high` 反例会以 HTTP `409` 硬性阻断 `PASS`（除非返工重扫清零，或附实测反驳依据传入 `dismissed_finding_ids`）。返工交给原作者，显式要求复验时必须取新证据，旧 `PASS` 不能再次交差。
- **合入顺序、只读护栏与差异归档**：委派工作先用 `workspace_merge_preview` 或 `workspace_diff(include_review=True)` 预检。预览结果明确区分候选自身冲突与主仓未提交改动：`has_conflicts=false` 但 `dirty_main_repo=true` 表示候选代码无冲突，但主仓存在未提交脏文件暂不可合入；若任务包配置了 `shared_readonly_paths`，准入期（`plan_readiness` / 派发）会检测大小写折叠、父子目录与通配符重叠并以 `409` 阻断冲突归属，合入前一旦工作区触碰了只读保护路径，`workspace_merge` 会以 HTTP `409`（`Shared read-only path modified`）硬性拦截。`workspace_merge` 支持传 `complete_step=True` 在合入成功后一步推进步骤完成（`$boost` A/B 择优传 `discard_bakeoff_peers=True` 时，自动将落选工作区归档为 `bakeoff_runner_up`、标记步骤 `superseded` 并清理目录）；`$teamwork` 上游波次正式合入后自动产出含契约文件 SHA-256 指纹的 `wave_handoff_pack`，在 `prepare_wave` 派发下游波次时自动注入 `upstream_handoffs`（前序带仓步骤未正式合入主树前拒绝提前派发下游）。合入、落选及清理前会自动将变更文件清单、增删行数与统一 Diff（默认上限 `256 KiB`）写入 `snapshot_manifest` 的 `diff_archive` 供清理后复盘，采集异常走 fail-open 不阻塞合入或清理，且从 `board_status(compact=True)` 与轻量工作区列表中自动剥离。Solo 直接改主工作区，没有分支要合；候选未变且证据有效时可直接收尾。
- **整轮集成验收与 `$boost` 单仓等树免终验（1.0.5 起新建的任务）**：多步任务中，每个步骤只验自己的候选内容，合入后凭"候选 PASS + 合入证明"直接 `complete`，不再单独做集成验收，后面的合入也不会让前面的验收作废。全部步骤合入后，用 `workflow_prepare_dispatch(dispatch_action="request_final_verify", verifier=...)` 请一位独立验收者（不能是任何步骤的作者）对整棵目录树按全部验收标准做一次集成验收，通过后再 `workflow_closeout_run`。只有一个且不带工作区的步骤时不需要这一步。**`$boost` 单工作区等树快路径**：当 `$boost` 仅含单个有效带工作区步骤（或 A/B 择优仅 1 个胜出合入、其余已作废），且合入瞬间满足**单工作区等树证明（`single_workspace_equivalence_proof`）**——Git 工作区同时满足 4 项条件（合入前主仓 `HEAD == base_commit`、合入前主仓干净 `dirty_main_repo == false`、合入后主仓 `HEAD^{tree}` 与候选 `PASS` 工件冻结时的 tree SHA 完全一致、步骤验收项 100% 覆盖任务包），非 Git 快照工作区同时满足 3 项条件（合入前主仓相对 `base_manifest` 零外部漂移、合入后受管路径摘要与候选 `PASS` 工件 `digest` 逐文件一致、验收项 100% 覆盖任务包），并在 `workflow_closeout_run` 实时重算复核确认合入后零篡改漂移时，免去重复的 `request_final_verify` 直接关单；一旦主仓在建仓后有过新提交、存在未提交脏文件或属多步骤合入，均自动退回执行 `request_final_verify`（合入后至关单前主仓文件被外部改动则抛出 HTTP `409` `StaleVerificationEvidence`）。最终验收不通过时，找到负责该验收标准的步骤，重新打开并返工，修好后再请一次最终验收。
- **旧任务**（1.0.4 及以前创建，`integration_gate="per_step"`）保持原来的规则：每步对整棵树做集成验收，后续合入会让前面步骤的验收过期，需要逐个重新验收。新建任务也可以在 `run_create` 时传 `metadata={"integration_gate": "per_step"}` 沿用旧规则；任务创建后不能再改。

## 从旧版升级

**v1.0.8 升到 v1.0.9（或更新到 `main` 分支最新提交）仍使用 schema 11，无需迁移数据库；旧任务沿用原验收规则。** 换版本（尤其涉及守护进程后端与控制台静态资源变更时）仍需要停止旧后台、更新插件及已安装的角色，并用新会话连接新版。插件缓存、后台进程和专用角色是三份不同的状态，不能只看市场里显示的版本。

从 v1.0.3 或其他 schema 10 版本升上来时，新后台第一次打开 `state.db` 会自动迁到 schema 11，保留全部任务，不必先跑离线脚本。停后台会打断正在执行的成员调用，先等活跃任务结束。如果旧后台仍在运行，新的 `tri_orchestrator` 会拒绝连接，原因写在数据目录的 `shim.log`（`Daemon upgrade required … An older daemon is still running (pid=…)`）。升级后仍开着的旧会话应重开。

- 迁移前先用 SQLite 备份接口把原库复制到数据目录下的 `backups/schema10-to-11-<UTC 时间>/state.db`，同目录的 `backup.json` 记录来源版本、校验和与恢复方法；备份通过 `quick_check` 并确认仍是 schema 10 后才开始迁移。剩余磁盘空间不足（少于原库加 WAL 的 1.2 倍再加 64 MiB）时后台拒绝启动，`daemon.log` 会写明还差多少空间；请先腾出空间再启动。离线脚本不能绕开这个限制：`scripts/upgrade.py` 要在 `--backup-dir` 所在磁盘上保留完整的升级前副本和候选副本，大约需要原库 2.5 倍再加 64 MiB 的剩余空间（`prepare` 和 `apply` 会先检查）；把 `--backup-dir` 放在另一块磁盘上时，数据目录所在磁盘只需容纳压缩后的结果。
- 自动备份默认保留 14 天，由存储清理删除（后台启动时和之后每小时各一次）；`TRI_ORCH_UPGRADE_BACKUP_RETENTION_DAYS=0` 表示永久保留。「存储与清理」报告中的 `upgrade_backups_bytes` 是这些备份占用的空间，网页控制台单独显示为「升级备份（backups/）」；清理删除过期备份时，控制台会弹出提示并在清理结果中列出。
- 迁移分两步：建表并写入 schema 11 的部分在一个事务里瞬间完成；把旧行里的整树清单改写为引用的部分按小批量事务进行，启动时最多占用 `TRI_ORCH_STARTUP_COMPACT_SEC`（默认 4 秒），剩余部分在后台每批约 100 毫秒继续，可随时中断，下次启动从断点续做。改写在启动预算内做完时，本次启动就在开始服务前执行一次 `VACUUM`；否则要等改写在后台做完后的下一次后台启动。
- **第一次启动后空间不会马上释放。** 在一份 368 MB 的实际库上，首次启动约 6–8 秒，后台再用约 7 秒做完改写；这时 `state.db` 仍约 368 MB，`backups/` 里另有一份约 368 MB 的升级前副本，合计约 740 MB。后台常驻，不会自行重启：等 `/api/health` 的 `manifest_compaction.done` 为 `true` 后，按第 1 步的核对方法再停一次后台，再调用一次插件工具让它重新启动；启动时的 `VACUUM` 不到 1 秒，`state.db` 降到约 30 MB（`daemon.log` 会记录 `Startup maintenance reclaimed space`）。升级前副本按上一条的期限保留。
- 迁移期间插件的 MCP 入口最多等待 120 秒（数据目录中有 `upgrade-progress.json` 且对应进程仍在运行时）。`/api/health` 新增 `manifest_compaction: {done, remaining_rows}`。
- 一旦迁移，v1.0.3 及更早版本会以 "newer than supported" 拒绝打开这份数据库；回退方法见下方「旧数据库：离线迁移与回滚」。
- 专用角色的版本标记是 `1.0.9/schema11`，旧角色会出现在 `stale_role_contracts` 中，需要按第 3 步同步。
- `scripts/upgrade.py` 仍可用于离线升级（要求没有活跃任务）。

1. **停写并确认要停的进程。** 等活跃任务结束，关闭使用旧插件的会话。先记录 `http://127.0.0.1:18790/api/health` 返回的 `pid`、`data_dir`、`schema_version`，与数据目录中 `daemon.pid.json` 的 PID 和地址核对，只停止匹配的后台。停服后备份数据目录（新后台迁移前还会在数据目录里自动另做一份；手动备份最好放到另一块磁盘，以免挤占迁移所需的空间）；安装器的配置备份不包含任务数据库。数据库早于 schema 10 的，先执行下方的离线迁移。
2. **更新插件。** 固定在旧标签时，依次运行下面三条命令。若原来跟踪默认分支，改用 `codex plugin marketplace upgrade tri-orchestrator`，然后运行第三条；若登记的是本地源码市场，则检出目标标签并重跑该版本的安装脚本。

   ```sh
   codex plugin marketplace remove tri-orchestrator
   codex plugin marketplace add gongyuanshen/codex-orchestrator@v1.0.9
   codex plugin add tri-orchestrator@tri-orchestrator
   ```

3. **同步角色。** 只在装过专用角色时需要：从新标签的完整源码执行前面对应平台的角色安装命令。检查四个钩子的信任状态。
4. **确认新后台。** 用 `codex plugin list --marketplace tri-orchestrator` 看缓存版本，打开新会话并调用一次插件工具，再读 `/api/health`。本版应返回 `software_version` 为 `1.0.9`、`schema_version` 为 `11`，`capabilities` 含 `manifest_store_v1`，`data_dir` 仍是原目录。只有从 schema 10 首次迁移且改写未在首次启动完成时，才需等 `manifest_compaction.done` 为 `true` 后再重启以回收空间。`stale_role_contracts` 列出带旧版本标记的角色；空列表不代表六个角色都已安装。

### 旧数据库：离线迁移与回滚

下面以 PowerShell 为例。在**新版本的源码根目录**执行，输入旧插件缓存目录、原数据目录和一个**尚不存在**的备份目录的绝对路径。三者与源码的 `plugin` 目录不能重叠。非默认端口要给 `prepare` 加 `--port` 和实际端口号。每条命令成功后再执行下一条。

```powershell
$old = Read-Host '旧版插件缓存目录'
$data = Read-Host '原后台数据目录'
$backup = Read-Host '新的升级备份目录'
uv run --locked --project ./plugin python scripts/upgrade.py prepare --source-plugin ./plugin --target-plugin "$old" --data-dir "$data" --backup-dir "$backup"
uv run --locked --project ./plugin python scripts/upgrade.py apply --database-only --backup-dir "$backup"
```

`prepare` 备份数据库和新旧插件文件；`apply --database-only` 在备份目录中迁移并核对历史数据，通过后才更新原数据库，不会改写旧插件缓存。现在安装目标版本、启动新后台，再从同一终端核验：

```powershell
uv run --locked --project ./plugin python scripts/upgrade.py verify --backup-dir "$backup" --keep-backups 3
```

如果需要撤回此次数据库迁移，先停新后台，执行下面的命令。成功后按原来源装回旧版本、同步旧角色，再启动后台。若数据库已有升级后的新写入，脚本会拒绝覆盖，不要强行还原旧库。

```powershell
uv run --locked --project ./plugin python scripts/upgrade.py rollback --backup-dir "$backup"
```

schema 11 另有两个离线命令（都要求先停后台，端口非默认时加 `--port`）：

```powershell
# 把剩余的清单改写做完并 VACUUM（通常不需要，后台会自动完成）
uv run --locked --project ./plugin python scripts/upgrade.py compact --data-dir "$data"
# 把所有引用展开回行内格式，数据库回到 schema 10（会先备份到 backups/schema11-before-downgrade-<时间>）
uv run --locked --project ./plugin python scripts/upgrade.py downgrade --data-dir "$data" --to-schema 10
```

回退 schema 11 的办法：

| 情况 | 做法 |
| --- | --- |
| 用 `upgrade.py apply` 升级，之后没有新写入 | `upgrade.py rollback --backup-dir "$backup"` |
| 后台自动迁移，或迁移后已有新写入 | 停后台，用本版源码执行 `upgrade.py downgrade --to-schema 10`，再装回 v1.0.3。降级把清单展开回行内，数据库会长回迁移前的大小（实际库上从 30 MB 回到约 384 MB），另在 `backups/` 留一份降级前副本；脚本不检查剩余空间，请先在数据目录所在磁盘留出不少于迁移前数据库大小的空间 |
| 可以放弃迁移后的写入，且升级备份仍在（默认保留 14 天） | 停后台，把 `backups/schema10-to-11-*/state.db` 复制回数据目录，删除 `state.db-wal` 和 `state.db-shm`，再装回 v1.0.3；仍装着本版就启动的话会再次自动迁移 |
| 误装回 v1.0.3 | v1.0.3 的后台、MCP 入口和 `--gc` 都会拒绝 schema 11，不会改动数据；按上面任一方式回退即可 |

`tri-orchestrator-daemon --gc --vacuum` 会在清理后对 `state.db` 执行 `VACUUM`，只在后台未运行时生效。

## 数据存在哪里，哪些能清理

| 位置 | 内容和保留规则 |
| --- | --- |
| Windows：`%LOCALAPPDATA%\tri-orchestrator`；macOS / Linux：`~/.local/share/tri-orchestrator` | `state.db` 保存任务历史，`receipts/` 保存回执，`daemon.log` 和 `shim.log` 用于排错。`results/` 存放过大而未直接返回的工具结果；收到 `delivery: "file"` 时按返回路径读取，不要重新执行写操作。 |
| 源码根下的 `.swarm-workspaces/` | 作者的隔离副本。清理前确认已合入且没有未合入改动。被 Git 或快照规则忽略的文件不计入改动，不要把唯一副本放在这里。 |
| `CODEX_HOME/backups/` | 安装前基线和配置、角色备份，默认保留基线和最近三份安装备份；不是运行数据库的备份。 |
| 数据目录下的 `backups/` | schema 自动升级前的数据库备份（`schema10-to-11-*`，实际库约 368 MB）和 `upgrade.py downgrade` 前的备份（`schema11-before-downgrade-*`）。两者都带 `backup.json`，本版后台的存储清理在 14 天后删除（`TRI_ORCH_UPGRADE_BACKUP_RETENTION_DAYS`，`0` 为永久保留）；没有 `backup.json` 的目录不会被清理。装回 v1.0.3 后不再自动清理，需要时手动删除。 |

正常收尾不会把仍在工作的成员标为已停：任务可以完成，收尾结果会列出这些成员，并保留他们正在使用的工作区。有待投递或待澄清的人类指令时，先处理并留下回执，再完成任务。手工归档或标记失败时，如果已核对的成员或控制请求发生变化，控制台会重新加载名单，要求再次确认。

控制台顶栏的「存储与清理」会区分可清理、含改动和需核查的项目。自动清理默认每小时运行，只处理过期结果缓存，以及已完成、归档或失败任务中超过保留期且通过检查的已合入工作区。对于 Git 工作区，合入提交必须还能从源码仓库的普通本地分支或标签找回；仅有临时工作区分支、预览引用或尚未过期的 Git 对象不算。未合入或仍被使用的工作区会保留。

要手动检查，在对应版本的源码根目录先预演，确认列出的内容后再清理。若使用自定义数据目录，请在同一个终端设置 `TRI_ORCH_DATA_DIR` 指向该目录。

```sh
uv run --locked --project ./plugin tri-orchestrator-daemon --gc --gc-dry-run
uv run --locked --project ./plugin tri-orchestrator-daemon --gc
```

**未合入的工作区不会被自动清理。** 已结束的任务若留下从未合入、与基线完全一致的副本，可以在面板中单独作废。`workspace_discard` 的 `dry_run=true` 只检查；只要有改动、作者仍在工作、原生动作未对账或链接工作区被锁定，就不能作废。

## 工具和配置

日常在对话中输入模式名即可。要诊断或手动接续某一步，MCP 默认展示 **20 个核心工具**；另外 **17 个**通过 `tool_advanced` 使用。下面是完整的 37 个工具：

| 用途 | 默认可见 | 通过 `tool_advanced` 调用 |
| --- | --- | --- |
| 轮次与任务包 | `run_create`、`run_list`、`task_packet_save`、`task_packet_get` | `run_update`、`session_bind` |
| 消息板与成员 | `board_post`、`board_read`、`board_status`、`worker_control_ack` | `board_channel_list`、`worker_register`、`worker_heartbeat`、`worker_status_update` |
| 派单与收件箱 | `workflow_prepare_dispatch`、`native_action_record_call`、`inbox_get`、`inbox_wait` | `native_action_update`、`inbox_send`、`inbox_ack` |
| 实现与验收 | `workflow_author_turn`、`workflow_verifier_turn`、`workflow_closeout_run` | `workflow_step_save`、`workflow_step_advance`、`artifact_capture`、`verification_record`、`workflow_review` |
| 工作区 | `workspace_status`、`workspace_diff`、`workspace_merge_preview`、`workspace_merge` | `workspace_create`、`workspace_cleanup`、`workspace_discard` |
| 工具查询 | `tool_advanced` | — |

同时查看同一工作区的状态、差异和冲突时，调用一次 `workspace_diff(workspace_id, include_review=True)`。返回原差异字段和 `status`、`merge_preview` 两个对象。非 Git 模式只扫描一次副本和一次主树；结果仅供查看，合入时重新校验。只需要一项或要指定 Git 目标分支时，仍用原单项工具。

例如 `tool_advanced(tool="workspace_discard")` 只返回参数说明，并不会删除工作区；传入 `arguments` 才调用工具。命令行有五个入口：`tri-orchestrator-mcp` 连接 Codex 和后台，`tri-orchestrator-daemon` 提供本机服务与清理命令，`tri-orchestrator-verify` 在验收者终端跑冻结的命令，`tri-orchestrator-challenge` 做只读盲审，`tri-orchestrator-hook` 处理四个生命周期事件。

| 环境变量 | 默认值及用途 |
| --- | --- |
| `TRI_ORCH_HOST`、`TRI_ORCH_PORT`、`TRI_ORCH_DATA_DIR` | 监听 `127.0.0.1:18790`；数据目录按上表选择。`TRI_ORCH_PORT_RANGE` 默认 `18800..18999`，是工作区测试端口池，不是控制台端口。 |
| `TRI_ORCH_GIT_BACKEND`、`TRI_ORCH_MAX_SNAPSHOT_MB`、`TRI_ORCH_DIFF_ARCHIVE_MAX_BYTES` | Git 后端默认 `clone`，可选 `worktree`。非 Git 快照上限默认 `500` MB，`0` 表示不限制。合入/清理前 Diff 归档正文上限默认 `262144` 字节（`256` KiB），设为 `0` 时仅归档文件状态清单与增删行数、不存 Diff 正文（已在 `plugin/.mcp.json` 白名单中）。 |
| `TRI_ORCH_GC_INTERVAL_SEC`、`TRI_ORCH_WORKSPACE_RETENTION_SEC` | 后台启动时清理一次，之后默认每 `3600` 秒一次；符合条件的已合入工作区默认保留 `86400` 秒。 |
| `TRI_ORCH_RESULT_TTL_SEC`、`TRI_ORCH_RESULT_MAX_FILES` | 大结果缓存默认保留 `86400` 秒，最多保留最近 `50` 份。 |
| `TRI_ORCH_STALL_SEC`、`TRI_ORCH_WATCHDOG_INTERVAL_SEC` | 心跳停滞基准默认 `300` 秒，实际阈值按角色调整；后台每 `15` 秒检查一次。 |
| `TRI_ORCH_TOOL_TIER`、`TRI_ORCH_HOST_WAKE` | 工具默认 `core`，设为 `full` 可展开全部 37 项。唤醒默认 `off`，由协调者中转；`auto` 只在宿主支持且启用对应功能时返回宿主唤醒提示，不证明消息已送达。 |
| `TRI_ORCH_STALE_BACKGROUND`、`TRI_ORCH_STARTUP_COMPACT_SEC`、`TRI_ORCH_UPGRADE_BACKUP_RETENTION_DAYS` | 后台证据复核默认开启，`0` 恢复 v1.0.3 的钩子行为；自动迁移在开始服务前最多改写 `4` 秒；自动升级备份默认保留 `14` 天，`0` 永久保留。三者都在 `plugin/.mcp.json` 的白名单中，由插件拉起的后台也能读到。 |
| `TRI_ORCH_BASE_URL`、`TRI_ORCH_HOOK_TIMEOUT_SEC` | 只影响钩子。默认按监听地址和端口连接后台，RPC 超时 `1.2` 秒，硬上限 `1.5` 秒。 |
| `CODEX_HOME`、`CODEX_BIN` | 前者默认为 `~/.codex`；后者可指定宿主盲审使用的 Codex CLI 路径。 |

后台配置在进程启动时读取。只开一个新会话会复用健康的旧后台；要更换端口、数据目录或默认工作区后端，先结束活跃任务、按升级步骤核对并停止旧后台，再从设好变量的环境启动。

## `main` 分支最新变化（v1.0.9 之后）

- **`$boost` 4 步极速攻坚内核、多切片反证与单仓等树免终验。** `workflow_prepare_dispatch(dispatch_action="boost_begin")` 一步完成建轮、任务包冻结与 Solo / 单仓委派 / `bakeoff_variants` 双仓 A/B 竞速开局，并支持按 `(session_id, message_key)` 幂等重放恢复；接入可选 `expectation="fail_before_fix"` 红灯复现基线（`repro_baseline`）与 `tri-orchestrator-challenge` 多切片只读反证入库（`challenge_report_file` 校验伴生 `.sha256` 及 `artifact_id` 源码绑定，未消项 `critical` / `high` 反例以 HTTP `409` 阻断假阳性 `PASS`）；`workspace_merge(complete_step=True, discard_bakeoff_peers=True)` 支持合入即完步与落选方案 `bakeoff_runner_up` 归档；干净单工作区满足等树证明（Git 4 条件 / Snapshot 3 条件）且关单实时复核零漂移时免去重复 `request_final_verify`（隔离沙盒实测主协调器 MCP 调用 Solo 降至 `4` 次、单仓委派降至 `6` 次）。
- **`$teamwork` 结构化契约、只读公共路径护栏与波次自动交接。** `task_packet_save` 新增 `locked_decisions`、`non_goals`、`shared_readonly_paths`、`interface_contracts` 与可选 `status="draft_review"` 架构确认门（`plan_gate`），按版本落入 `runs.metadata_json`；准入与合入四处闭环拦截只读公共路径越界（支持大小写折叠、父子目录与通配符，违规合入返回 HTTP `409`）并校验 `producer_step_key → consumer_step_keys` 依赖拓扑；单主会话 `milestone` 默认 `handoff_required=False`，上游波次正式合入主树后自动产出含契约文件 SHA-256 指纹的 `wave_handoff_pack`，并在 `dispatch_action="prepare_wave"` 波次批量建仓派发（配合 `record_group`）时自动注入下游 `upstream_handoffs`（实测 3 里程碑跨模块主协调器 MCP 调用降至 `18` 次）。
- **验收合入底座加固（P1-1 / P1-2）与三模式控制台首屏主焦卡。** `workflow_verifier_turn(phase="prepare")` 强制绝对路径 `cwd`，`phase="record"` 的 `criteria_results` 严格收敛为 `{"criterion", "status"}` 双字段；合入预览明确区分 `has_conflicts=false` 与 `dirty_main_repo=true` 暂不可合入。`/api/runs/{run_id}/snapshot` 新增 `boost_evidence`、`packet_contracts`、`wave_handoffs` 只读投影（`board_status(compact=True)` 100% 剥离反证长正文与 Diff 补丁）；`/boost` 首屏新增「攻坚与反证证据卡」（`Red → Green` 对照条、分级反例面板、Bake-off A/B 对比与落选归档 Diff），`/teamwork` 首屏新增 `draft_review` 待确认顶栏与「架构契约与波次门禁卡」并默认打开 Dependency DAG 高亮阻塞契约节点。
- **零 Schema 迁移与零核心工具膨胀。** 保持 `SCHEMA_VERSION = 11`（0 DDL 变更，通过 `11 → 10 → 11` 升降级完整性校验）和 `workflow5`；默认公开核心工具维持 **20 个**不变，`tools/list` 紧凑 JSON 体积较 `ec0142a` 仅 `+0.13%`（`+17 B`）。全仓 1,597 项回归测试通过。
- **Boost 与 Teamwork 全面对齐 Swarm v2 控制台。** `/boost` 与 `/teamwork` 同步启用统一的四视图与像素龙娘五态角色视觉、环形运行进度、「进行中」实时步骤列表、内联可展开的步骤验收标准与实测证据卡（Boost 标注本地 Solo / 委派执行，Teamwork 展示任务包版本、文件归属覆盖与计划就绪状态条）、协调者皇冠大卡配横向成员切换条，以及关系图龙娘节点、浅色/深色主题与 `prefers-reduced-motion` 支持。
- **工作区检查器重排与清理后 Diff 快照归档。** 检查器首屏重排为「工作区摘要与按态快捷操作 → 变更文件状态清单（点击联动定位）→ 分文件可折叠彩色 Diff」，低频环境元数据收进底部「技术详情与环境」。`snapshot` 与 `git_clone` 工作区在合入及清理前自动持久化轻量 `diff_archive`（默认上限 `256 KiB`，由 `TRI_ORCH_DIFF_ARCHIVE_MAX_BYTES` 控制，采集异常 fail-open 且不增加 `board_status(compact=True)` 载荷），任务关单清理工作区目录后仍可完整复盘合入变更。
- **成员紧急控制降噪与人工消息闭环回显。** 「请求暂停 / 请求结束任务」仅对活跃可控制成员或已有控制记录的成员显示，并提供等待协调者轮询计时、恢复说明与回执状态；底部「发送人工消息」在非活跃任务自动隐藏（按 `run_id` 保留草稿），目标简化为「发给协调者」与「转达给指定成员」两档，并在消息板实时渲染处理状态徽章（`human_message_states` Web 只读投影）。新增 350 项前后端回归测试覆盖。
- 保持 schema 11 和 workflow5，无需迁移数据库；因同时更新守护进程后端与网页静态资源，更新后请先停止旧后台，再用新会话启动。

## v1.0.9 的变化

- **像素龙娘角色与多状态动画。** 新增像素精灵生成脚本与 `/mascot-sprites.js` 静态路由（7 套配色，含协调者金色小皇冠；`head` 24×24 眨眼/说话帧与 `full` 90×90 翅膀/挥手/摆尾动画帧）。成员页、消息板、关系图（Hive / Mentions）、概览页、空状态与 Swarm 入口统一为同一套角色视觉，通过 CSS `steps()` 展示工作中、待命浮 `Z`、停滞告警、已停灰显与完成五种状态，遵守 `prefers-reduced-motion`，并支持在「更多 → 显示设置」里随时切回首字母头像。
- **Swarm 概览页结构改版。** 目标卡与进度卡之间新增「进行中」实时步骤列表（含成员角色标签）；进度卡改为环形进度与「已完成 / 接下来」分组展开；工作线程卡支持查看当前动作并就地展开验收标准与证据；团队成员区改为协调者大卡配合横向成员方块条点击切换；完成态显示像素龙娘完成提示。
- **成员页与关系图联动。** 成员页按「活跃中 / 待命 / 已退役」分组并展示当前任务；Hive 回放时当前消息涉及的发送者与收件人同步播放工作动画，Mentions 节点与高清导出保持兼容。
- 沿用 schema 11 和 workflow5，从 v1.0.8 升级无需迁移数据库。因新增 `/mascot-sprites.js` 路由，升级后请停止旧后台并用新会话启动新版。

## v1.0.8 的变化

- **大型工作区。** 一次 `workspace_diff(include_review=True)` 即可取得状态、差异和合入预览。Windows 本地大项目分批复制、复用同一请求内的读进程，写入前仍逐文件复核 SHA-256。
- **消息板。** 首屏显示最新 100 条消息，可向前翻页，断线重连后补读。JSON 和 Markdown 导出不再截断到前 10,000 条。
- **关单。** 核对返回的任务与清理结果。回包丢失时给出只读核对方法，不自动重放写操作。
- **Windows 验证。** 修复命令退出后可能误报仍有子进程的问题。遇到单个残留计数时，只有进程列表为空且计数归零才接受原退出码；仍有子进程或查询失败时继续阻止验收。
- **实测。** 在同一台 Windows 电脑上，4 万文件非 Git 项目的 MCP/HTTP 两步流程中位数从 181.45 秒降至 81.48 秒，关单从 40.67 秒降至 12.67 秒。基线取 5 轮完整回包，新版取 3 轮；不含模型执行时间。详见[复测报告](docs/verification/v1.0.7-performance-candidate/report.md)。
- 沿用 schema 11 和 workflow5，从 v1.0.7 升级无需迁移数据库。升级后请新开 Codex 会话。

<details>
<summary><strong>更早版本的变化（v1.0.7 – v0.6.12）</strong></summary>

## v1.0.7 的变化

- **在 Codex 对话中查看进度。** 主协调者按里程碑同步原生步骤。Boost 区分实现与独立验收，Teamwork 展示阶段，Swarm 将并行工作合并为一步并显示提交数。返工会回退进度，终验和关单仍以看板回执为准。
- **适配新版多代理工具。** 普通会话保留协作能力，独立盲审隔离多代理工具。修正 Swarm 复用原验收者和 Boost 返工唤醒原作者的流程。
- **修正任务与模型归属。** 启动、压缩恢复和提交提示时按最深匹配目录选择任务；识别带插件名称的模式指令，避免将旧线程的模型和推理档位显示给新成员。
- **修正看板状态显示。** 区分暂停与终止，补充关系图回归测试。
- 继续使用 schema 11 和 workflow5，从 v1.0.6 升级无需迁移数据库。

## v1.0.6 的变化

- **全新 Antigravity 风格统一控制台（Boost / Teamwork / Swarm 全模式覆盖）。** 概览、消息板、成员与关系图四个主视图全面对齐极简白/深色设计，保留模型标记、推理档位、二级子代理树、验收证据抽屉、工作区检查器与任务包。
- **四边栏自动收起与独立固定按钮。** 上、左、右、下四条边栏支持悬停展开并在移开 10 秒后自动收回，每条边栏独立提供「固定 / 已固定」按钮；底部收起态为居中悬浮胶囊，点击直达输入并支持 `Escape` 无回弹收起；顶部未固定展开时自动避让已固定的左右边栏标题与取消固定按钮。
- **降噪与关系图精修。** 消息板默认隐藏 `@workflow` 系统流转日志（可在筛选栏开启，跳转原消息号时自动显示）；概览页自动折叠 3 名及以上收尾残留；关系图支持 Hive 回放蓝箭轨迹与帧预览条、Mentions 去孤立系统节点与自适应胶囊宽、双色时间轴及一键导出高清 PNG。
- **收尾与观测修复。** 补齐未处置原生动作失败的关单阻断、工件修订与集成代数元信息以及看门狗心跳细节。
- 继续使用 schema 11，从 v1.0.5 升级无需迁移数据库。

## v1.0.5 的变化

- **多步任务只做一次整轮集成验收。** 各步仍要有独立候选验收；合入通过的候选后，后续合入不会让前一步从头复验。全轮合入后由非作者复查所有验收标准，再关单。旧任务保持逐步集成验收规则。
- **整轮验收失败可原地返工。** 关单前保留工作区，原作者修复后再验收；重新打开的步骤未通过、验收后变更步骤或改动源树，均不得直接关单。
- **收尾提示更准确。** Stop 会点名仍在集成验收阶段但证据已过期的步骤，并在需要整轮集成验收时给出下一步；晚绑定的 `session_bind` 也支持显式 `allow_parallel=true`。
- 继续使用 schema 11，从 v1.0.4 升级无需迁移数据库。

## v1.0.4 的变化

- **钩子快速路径。** Stop / UserPromptSubmit / SessionStart 钩子改用 `hook_projection`：只读取钩子用到的步骤列、验收记录和 checkpoint 中的少数小字段，不再解码整树文件清单，也不再调用完整的 `board_status`，因此耗时不再随仓库文件数和合入次数增长。返回给钩子的字段、提醒文本和 `blocked_key` 与 v1.0.3 相同；设置 `TRI_ORCH_HOOK_PROJECTION_CHECK=1` 时，每次钩子都会与 `board_status(compact=True)` 逐项比对，不一致即报错（仅用于测试）。
- **过期证据复核分三态。** 所有步骤完成后，钩子的证据新鲜度复核结果为 `fresh`、`stale`、`pending` 之一（另有 `partial`、`skipped`），写入新增字段 `stale_check`、`stale_check_complete`、`stale_check_age_sec` 和 `hook_elapsed_ms`。后台进程会按数据库指纹缓存完整复核结果：干净结果缓存 10 秒，过期结果缓存 60 秒；钩子时限内做不完的复核交给单独的后台线程完成。复核未完成时，Stop 仍会拦截，提示「等待 closeout 收尾；证据新鲜度复核未在时限内完成（后台复核中）」，提醒不会丢失。后台查实过期后，下一次 Stop 会换一个拦截键，并点名需要 `reverify` 的步骤。`workflow_closeout_run` 和 `complete` 仍会完整重新哈希，门禁不受缓存影响。设置 `TRI_ORCH_STALE_BACKGROUND=0` 可关闭后台复核和缓存，恢复 v1.0.3 的行为（每次钩子在 0.55 秒内复核）。
- 修复：钩子在受时限约束的复核中校验回执时，复用同一次扫描且遵守时限，不再无限时重新扫描整棵树；按块哈希的块大小从 1 MiB 改为 64 KiB；轻量步骤读取时也去掉 `merge.source_manifest`。
- **数据库体积大幅缩小（schema 11）。** 合入记录、准入基线和验收产物中的整树文件清单（`{路径: sha256}`）以前按行内 JSON 保存，同一份清单常在一行里重复五六次，每次合入还会再存一遍；用户实际库 368 MB 中约 360 MB 是这些重复清单。现在每份不同的清单只按内容哈希存一次（zlib 压缩），行内只留 `{"$manifest": "<sha256>", "n": 文件数}` 引用；只有白名单路径上不少于 1024 字节的清单会被外置，其余字段保持原样。读取门禁数据时引用会被展开成与原来逐键相等的字典，所有已存摘要（产物 digest、验收清单 digest、合入证明 digest）无需重算，验收、过期检测、合入证明、工作区清理和收尾门禁的行为不变；控制台和 RPC 返回的内容也不变。在用户实际库的副本上，自动迁移并 `VACUUM` 后体积从 368 MB 降到约 30 MB。已不被引用的清单在存储清理时删除（保留 10 分钟宽限）。
- **版本不一致时报错更清楚。** 新插件遇到仍在运行的旧后台时，在 stderr 和 `shim.log` 中写明旧后台的 `pid`、数据目录和处理方法；旧会话遇到新后台时提示重开会话。`scripts/upgrade.py` 出错时输出一行 JSON 错误，不再打印 Python 堆栈。
- 数据库升级到 schema 11（见「从旧版升级」），迁移后不能再与 v1.0.3 互换使用；回退请用 `upgrade.py downgrade --to-schema 10`。

## v1.0.3 的变化

- **过期证据提醒不再被无关成员压掉。** v1.0.2 中，只要任务里有任一成员已暂停或已停止，Stop 钩子就不再提示 `reverify`；现在只有过期步骤自己的负责人或验收者暂停时才不拦截，其余情况照常点名过期步骤。
- **钩子扫盘严格受时限约束。** 过期证据检查在 `0.55s` 时限用尽时立即跳过（逐步检查时限），大文件分块计算哈希，大仓库不再因钩子超过 `1.2s` 而丢掉收尾提醒。
- **卡住步骤只提醒一次。** 协调者记录过的任一观察（`running`、`idle`、`interrupted`、`ended`）都视为已确认心跳超时，观察过期后不再在两种原因之间来回切换、每轮重复拦截；Stop 提示最多列出 2 个步骤，保证「归档 / 不要在同一目录新开 run」的指引不被 500 字上限截掉。
- **任务结束后派生的成员守卫改为显式记录。** 事后对账确认的 `spawn_agent` 只有在 `worker_status_update(status="stopped"/"killed")` 或控制台「标记已停止」后才解除工作区保护，重新登记、改为待命、新建工作区等写入都不会解除；控制台对这类成员也显示「标记已停止」。从 v1.0.2 升级后，此前已确认过的此类成员需再确认一次。
- **控制台：** 在未刷新的页面上对已结束任务点「暂停」，改为提示「任务已归档，请刷新页面」并自动刷新，相关错误统一显示中文。
- 继续使用 schema 10，从 v1.0.2 升级无需迁移数据库。

## v1.0.2 的变化

- **过期集成证据清晰点名与防钩子超时。** 顺序合入导致早期步骤整树集成证据过期时，`workflow_closeout_run`、`run_update(completed)` 与 `workspace_merge` 明确列出过期步骤、变更路径与 `reverify` 恢复指令；Stop 钩子改为提示具体 `reverify` 步骤（当原成员已暂停时不误拦），并通过 DB 清单预筛与 `0.55s` 扫盘上限避免大仓库钩子超时丢提醒。
- **卡住步骤可观测、不循环打扰。** 步骤卡在执行中（子代理超时或结束未提交）时，收尾报错点名阻塞步骤、成员与收件箱消息；Stop 钩子按派发/唤醒纪元仅提醒一次，`observe("running")` 确认存活后不再按心跳窗口重复拦截。
- **已结束任务残留成员展示与人工标记。** 已结束任务残留的 `working` / `waiting` 成员在控制台单独归入「任务已结束 · 登记未收尾」（含 SSE 状态切换即时重绘与拓扑图紧凑标签），支持带确认「标记已停止」（仅更新登记、保留工作区）；事后对账确认的 `spawn_agent` 在未确认停止前继续受工作区作废与 GC 保护。
- **同目录单活跃轮次与终态防覆盖。** `session_bind` 与 `workflow_prepare_dispatch` 延迟绑定统一执行同会话同根目录活跃轮次冲突检查；`POST /api/runs/{id}/status` 仅作用于活跃轮次，防止旧弹窗覆盖已结束任务的状态与关闭原因。
- 继续使用 schema 10，从 v1.0.1 升级无需迁移数据库。

## v1.0.1 的变化

- 并发创建非 Git 快照时，以工作区实际复制的内容为基线，避免未改动的副本覆盖刚合入的文件。
- 清理 Git 工作区前，确认合入成果仍有持久引用；主分支回退后，不会仅凭对象或临时引用还在就删除副本。
- 正常收尾只停止待命成员，保留仍在工作的成员和正在使用的工作区。手工归档或失败确认与实际审阅的成员和控制请求绑定，变更后须重新确认。
- 未投递或待澄清的人类指令会阻止任务完成，已结束的任务不再接受无法处置的新指令。
- 继续使用 schema 10，从 v1.0.0 升级无需迁移数据库。

## v1.0.0 的变化

- **轮次生命周期防冲突与安全收尾。** 统一会话主轮次绑定与排序，`stop_blocked` 保留原 `updated_at` 且离线迁移保持只读防护；`run_create` 默认拦截同一 `execution_root` 的并行活跃轮次（返回 HTTP 409 引导，支持显式 `archive_previous` / `allow_parallel`）；新增 `POST /api/runs/{run_id}/status` 安全改态/收尾接口及控制台收尾入口、确认弹窗与告警横幅，保护仍在 `working` 的成员并对 `force_resolve_controls` 留存审计记录；`workflow_closeout_run` 校验任务包并原子落盘，工作区清理遇 `PermissionError` 不破坏收尾结果，同时补齐 `board_post` 护栏与 `dismiss_clarification` 高级工具入口。
- **重型 I/O 脱离 SQLite 写锁与事件循环。** 工作区检出改为两阶段 `PreparedWorkspaceCheckout`（提交失败零孤儿回滚）；`ensure_project`、`verifier_turn(prepare)` 乐观并发、后台 GC 及 `inbox_wait` 活动记录移出写事务或卸载到后台线程，消除高并发阻塞。
- **工作区清理、看门狗与 Windows 稳定性加固。** 已终态已合入工作区在主树有后续编辑后仍可正常清理，失败任务的已合入副本可被 GC 回收（未合入副本继续保留），控制台清理失败展示真实 HTTP 409 原因；子目录与单文件采集统一遵守 `.triignore`；`_merge_git_gated` 保留后置异常不再误标 `merge_uncertain`；`plan_readiness` 与 `StallWatchdog` 按轮次错误隔离；Windows 端引入 `_ResilientRotatingFileHandler` 规避 `shim.log` 轮转 `WinError 32` 并分离 `daemon-bootstrap.log`；同时修复 `save_task_packet` 保留 `source_root`、`verify_runner` 心跳绕过代理、HTTP/SSE 剥离超大 `snapshot_manifest` 与 `workflow_updated` / `stall_hint` 实时推送、`codex_bridge` 兼容缺 `thread_source` 列的旧库、`/api/sessions` 组内轮次排序及心跳状态报错文案。
- 本版保留 schema 10，从 v0.6.14 升级无需迁移数据库。

## v0.6.14 的变化

- **子代理模型与推理档位固定继承主对话。** `$boost`、`$teamwork`、`$swarm` 三个模式、公共 Route A 契约及深度 1 角色模板统一移除按任务难度选档规则，明令禁止主代理或深度 1 成员在 `spawn_agent` 中选择、降档或覆盖 `model` 与 `reasoning_effort`（无论 `fork_turns="none"` 还是 `fork_turns="all"` 一律省略，固定继承主会话设置）。
- **后台派发与校验同步收紧。** `workflow_prepare_dispatch` 的 `spawn_agent` 提示新增 `omit_arguments: ["model", "reasoning_effort"]`；`worker_register` 与 `workflow_prepare_dispatch` 拒绝 `planned_source="explicit"` 的显式选档计划，同时保留对历史 `state.db` 观测记录的读取兼容。
- 本版保留 schema 10，从 v0.6.13 升级无需迁移数据库。

## v0.6.13 的变化

- **工作区清理不再漏看 Git 分支和 stash。** 克隆里仍有唯一副本就保留。非 Git 快照沿用创建时的忽略规则；合入前若目标文件已变，会停止而不是覆盖。存储报告和清理预演减少了重复读盘，真正删除前仍会复查。
- **派单、验收和收尾按本轮事实判断。** Solo 本地接单不再误报失败；重复上报不会覆盖已登记的回执；验收定位到正确的候选或集成目录，只认当前版本的结果。有尚未确认的宿主动作时，收尾不会把成员提前标成已停止。
- **升级和卸载只处理身份已核实的对象。** 轮转前校验备份内的新旧插件、数据库和元数据，保留同目录的其他文件；Windows 卸载先确认监听端口的进程确属该后台，身份不符就停止卸载。
- 本版保留 schema 10。Windows 完整套件与 Linux/macOS 的两项 POSIX 专项是不同的验收；后者可在仓库的 **POSIX release checks** 记录中查看。

## v0.6.12 的变化

- **Solo 少登记，不省验收。** 单步任务用 `accept_local` 一次接单，用 `submit_local_for_verify` 提交并准备验收。准备失败时提交一起回滚；协调者仍要唤醒独立验收者、核对回执并抽查。显式复验不会复用旧的通过记录。
- **等待和收尾分开显示。** 步骤做完、只差协调者收尾时，不再把验收者误报为卡死。派单断连可以按原消息键核对；角色版本过期、工作区不能作废的原因和未分类磁盘占用也能在控制台看到。
- **默认加载更少。** 按相同换行和 JSON 格式统计，Boost 入口、共享流程和核心工具描述合计由 32,158 降至 21,920 个 UTF-8 字节，减少 31.8%。这是固定输入大小，不是 token 数或任务耗时。
- **验证范围。** Windows 发布回归 1,092 项通过、3 项跳过。跳过项是 POSIX 命名管道、POSIX 进程组和需要明确旧基线及场景的升级演练；没有用这些结果推算真实多代理任务的提速。

</details>

## 卸载

只通过 CLI 安装过插件时，结束任务并核对、停止本机后台，然后移除插件和市场：

```sh
codex plugin remove tri-orchestrator@tri-orchestrator
codex plugin marketplace remove tri-orchestrator
```

Windows 如果还用脚本装过角色，可直接从完整源码根目录运行 `powershell -ExecutionPolicy Bypass -File scripts/uninstall.ps1`。它会处理插件、市场及能确认由安装器写入且未改动的角色；自行编辑过的角色保留。默认保留任务历史，只有明确要删除数据才加 `-RemoveDataDir`。

macOS / Linux 用上面的两条 CLI 命令移除插件和市场。另装过角色时，只处理能确认是安装器写入且未改动的角色：安装前有同名文件，从 `CODEX_HOME/backups/tri-orchestrator-baseline/agents/` 恢复；安装前没有才移除。不删运行数据目录即可保留历史。

## 开发与测试

在**非浅克隆**的完整仓库根目录运行 `uv run --locked pytest -q`。历史迁移测试会读取旧提交，部分集成测试还使用 Node.js、Codex CLI 和平台 shell。项目采用 MIT 许可证。

发布前再跑一遍端到端场景：`uv run --locked python scripts/e2e_scenarios.py`。它用当前仓库代码在临时目录和空闲端口上启动一个独立后台，通过 HTTP、控制台接口和真实钩子程序重放 S1–S5 这几类线上出过的问题（多步合入后的收尾、旧规则下的证据过期、卡住的步骤、收尾时仍在运行的成员、晚绑定会话、控制台重复关闭），逐项断言，结束后自动清理；不会碰 18790 端口上的后台、`state.db` 或 `~/.codex`。可以只跑部分场景，如 `... e2e_scenarios.py S1 S4`；加 `--keep` 保留临时目录。
