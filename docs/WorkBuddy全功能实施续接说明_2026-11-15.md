# WorkBuddy全功能实施续接说明

更新时间：2026-11-15，Asia/Shanghai。
项目绝对目录：`C:\Users\YU\Documents\ChatGPT\毕业设计`。
用途：新Codex对话接续已获用户批准的全功能实施及WorkBuddy派工，避免重新规划或重复提交任务。这是交接快照，实时状态以工作台原任务记录为准。

## 2026-11-16覆盖：5.11.3已适配，业务任务未新派发

优先读`docs/新对话续接摘要_2026-11-16.md`。用户明确要求先适配工具链再总结；本机Model Desk精确加入WorkBuddy5.11.3，144项离线检查和真实无提示词ACP/native fullAccess/SessionStart保护及关闭通过，刷新12项模型目录，实际HTTP和CLI已ready。模型/连接/权限/预算等设置保持，未发送推理提示词、积分是否恢复仍未知。旧MCP常驻连接需新会话加载，不声称两宿主原生GUI或真实业务验收。报告`C:\Users\YU\Documents\ChatGPT\multi-agent-collaboration\docs\WORKBUDDY_5.11.3_COMPAT_20261116.md`。

B02-02原`20261115-102401-c098fc`仍failed/settled/blocked、0/1；没有新task_id或waiter。**旧文“直接对blocked return-rework”需纠正**：本轮实读安装request_rework，blocked为终态会拒绝；不要重试/手改/放宽controller。后续按既有授权与正式支持接口明确一次有界升级/后续修复的归属，保留原失败和冻结c1–c4，不借新名无限重试。B01/B02-01 accepted保持、B02/G0未过、B03只有准备件未派。新对话再推进，不需要重批整体方案。本轮未Git操作/提交推送部署/内部或嵌套代理/应用模型/业务实现接管。

## 11:59 最新：B02-02资源失败且独立验收未通过（优先于全部历史）

原任务 **`20261115-102401-c098fc` 已于11:50:42 +08:00 failed/settled**，原始错误`credits_unavailable`。11:59:54经controller正式 **blocked**，原failed及整改**0/1**保留；不是running，不再附着等待或重发。没有换模型、充值、改权限/预算/控制器或接管业务实现。

Codex审查五个真实生产/测试文件（额外含声明未列的core/errors.py Retry-After透传），26前置锚点23保持。完整冻结根套件两失败后WS收尾挂住，已仅停止核对过PID/命令行的reviewer pytest；原退出4294967295。排除该一节点的诊断子集**162通过/1失败/1 deselected/5已知warnings/rc1**，不能算完整通过。独立复现旧resolve_session缓存放行已外部撤销会话、sync.begin撤销后服务器仍发业务event、重复Origin头HTTP200/WS连接成功。另两个原测试分别有时钟创建/推进不一致，以及忽略显式白名单并漏关闭连接的测试设计错误，不能冒充已证实生产失败。

报告`docs/B02-02独立验收与资源阻塞_2026-11-15.md`，证据`tmp/b02-02-independent-evidence.json`及同前缀probes/suite/runnable-suite/scope。block CLI不写逐条证据，controller criteria仍unknown，真实逐项fail在JSON/报告，未手改工作台。已保存**未派发**整改说明`tmp/b02-02-targeted-correction-pending.md`；先恢复固定WorkBuddy执行资源，再沿原记录支持的一次有界整改，不需再次批准整体方案；新派发前重查开关、前置hash及原含全部未提交内容的工作区、eligible=false和禁止自动commit。B01/B02-01既有accepted保留，B02整批/G0未通过。B03冻结输入已准备但未派发，禁止越过依赖。没有后台通知承诺。

## 10:24 B02-01已accepted；当前B02-02（优先于历史）

B02-01父`20261115-095634-ae8820`独立发现任务ID文案存在性差异与unknown scope reader放行，controller原失败/returned及唯一整改1/1保留。整改`20261115-101310-2ae93a`已10:23:43 controller accepted，Codex实际根命令104 passed/5已知warnings/rc0，原两反例及7个响应对、无状态/文件变动和校园retry/task合法200均通过。证据`tmp/b02-01-acceptance.json`及`tmp/b02-01-rework-independent-*`，不是只采信执行器自报。B01前置与非目标锚点保持。

当前只跟进 **`20261115-102401-c098fc` B02-02会话请求边界**，10:24:01派发，固定WorkBuddy/deepseek-v4.1-flash，新会话/complex；实读workspace.eligible=false/无created，原含未提交工作区串行、不自动commit。quiet waiter85190，新对话不用旧会话，安装venv `dispatch_task.py --wait-task 20261115-102401-c098fc`重新附着，无project参数，不重派。冻结文档`docs/superpowers/plans/2026-11-15-B02会话请求边界冻结验收.md`、任务/路由`tmp/b02-02-session-boundaries-*`、hash`tmp/b02-02-before.json`。验证fresh会话、WS双向失效、准确Origin/CSRF与有界登录节流；无schema/真实个人资料/外部模型/部署决定。settled后全改动审查+冻结独立验收，最多一次整改。B02/G0未接受，B03尚未派发。无后台通知承诺。

## 09:56 当前B02-01；B01全批accepted（优先于历史）

**B01-03`20261115-094402-55f0a2`09:56:08 accepted，B01全批通过。** 独立93测试、17个保持活跃WAL/故障保留/恢复模型读取探针、最终源码隔离重建新sidecar8项全部通过。证据`tmp/b01-03-acceptance.json`及`tmp/b01-03-independent-*`；新构建`tmp/b01-03-final-build-e267q3yr`，未覆盖旧bundle。B01-01/02 accepted均有效，旧失败/blocked保留。仅SQLite文件/每次已有库启动备份/恢复新路径；没有真实DB、部署、安装或IPC验收。G0仍依赖B02–B06。

当前只跟进 **`20261115-095634-ae8820` B02-01知识私域授权与个人ready检索**，09:56:34派发，固定WorkBuddy/deepseek-v4.1-flash、新会话、complex，实读workspace.eligible=false/无created，原工作区串行不自动commit。quiet waiter49942；新对话不用旧会话号，可安装venv `dispatch_task.py --wait-task 20261115-095634-ae8820`，不带project。无后台通知承诺。

冻结`docs/superpowers/plans/2026-11-15-B02私域与会话分步冻结验收.md`，输入/路由`tmp/b02-01-private-boundaries-*`、hash`tmp/b02-01-before.json`。已有scope/owner字段，无schema变更；当前任务修owner个人ready实际检索、管理版本/task/feedback各ID/列表/计数及授权域hash查重。settled后实际全改动和A/B/admin矩阵/冻结根命令独立验收；B02-02 HTTP/WS会话/Origin/CSRF/节流尚未派发，二者通过才算B02。

## 09:44 当前任务B01-03（优先于以下全部历史）

**B01-02已accepted**：`20261115-092430-1095d5`于09:43:28经controller四项独立pass，实际74测试通过，原三反例全无损拒绝、调用方事务可回滚、26模型完整比较无差异；证据`tmp/b01-02-authorized-acceptance.json`及`tmp/b01-02-authorized-review-*`。旧blocked/计数保持，不重复核心验收或重做底座。

当前只跟进 **`20261115-094402-55f0a2` B01-03**，09:44:02派发，固定WorkBuddy/deepseek-v4.1-flash，新会话、complex，实读workspace.eligible=false/无created，原工作区串行、不自动commit。quiet waiter19533；新对话不用旧会话号，安装venv `dispatch_task.py --wait-task 20261115-094402-55f0a2`可附着，无project参数。无后台通知承诺。

冻结`docs/superpowers/plans/2026-11-15-B01启动与恢复冻结验收.md`，输入/路由`tmp/b01-03-startup-recovery-*`、hash快照`tmp/b01-03-before.json`。共同startup迁移先于seed/ready，WAL一致备份，失败保留诊断库+backup、新目标恢复，临时输出构建/无头启动新sidecar；不触真实库/APPDATA/既有bundle，不提交推送部署、不内部或嵌套代理。settled后真实全改动+冻结根命令+独立失败恢复+新sidecar证据，再controller验收。B01/G0未通过，B02未派发。用户普通细节自主决定、重大范围/个人数据/应用模型/真实部署再问。

## 09:24 人类授权后新任务（优先于下文blocked等待授权）

用户已明确授权有界额外整改，并要求普通变更自行决定、重大变更再问。真实任务 **`20261115-092430-1095d5`** 已在09:24:30 +08:00派发，固定WorkBuddy/deepseek-v4.1-flash、新会话、complex预览通过。已核实workspace.eligible=false/无created，安装控制器支持的原项目绝对测试命令使其在当前含未提交基线的原工作区串行执行、不自动commit。旧`084830-d68aaf` blocked及1/1保持，不恢复。输入/路由/快照均`tmp/b01-02-authorized-correction-*`。

本轮quiet waiter工具会话77450；丢失用安装venv `dispatch_task.py --wait-task 20261115-092430-1095d5`，不附加project等参数。没有后台通知承诺。只修三已复现冻结契约缺口并明确显式Connection不隐式提交调用方事务；B01-01不重做，B01-03/B02未派发。settled后检查实际完整改动并重跑冻结根命令和独立反例，不仅采信worker。新任务不代表无限整改，旧历史不抹除。

## 09:19 最新终态（优先于以下全部历史）

`20261115-084830-d68aaf`于09:15:24 +08:00 completed/settled，Codex冻结独立验收未通过c2/c3，09:19:47通过controller正式 **blocked，整改1/1保持**。本轮quiet waiter9428已退出；不再等待、恢复父任务或另名重派。

实际根命令41 passed；26模型与冻结DDL完整类型/default比较无差异、精确legacy行保留、原7个锚点哈希保持。但合成反例证明：server default漂移被adopted并生成版本表；部分索引被当完整索引；畸形alembic_version表只要有已知字符串就unchanged。这些均属派发前冻结要求。报告`docs/B01-02独立验收_2026-11-15.md`，独立逐条件证据`tmp/b01-02-independent-evidence.json`，原始观测`tmp/b01-02-independent-probes.json`，拒绝verdict exit1及scope同前缀。controller block reason含证据路径；block CLI不能写逐条件证据，未手改记录或伪造accepted。

B01-01 accepted有效，不重做；B01-03/B02尚未派发，整体B01/G0未通过。按用户当前明确的唯一整改上限，本轮不能再自动重试，需要对一次有界额外WorkBuddy整改作明确授权；不重批整体方案、不换执行器、不开内部或嵌套代理。全部未提交内容及历史失败保留。已记录但未另增门槛的风险：迁移会提交调用方已有事务，后续启动编排须明确连接所有权。

## 0. 07:01 后续接必读更新

**08:48当前任务更正：`20261115-084830-d68aaf`（quiet waiter98676）**，父`084535-d86b5a`因旧HEAD隔离副本缺未提交前置、继而访问`.git`保护拒绝而failed/settled，无业务写入。Codex已通过controller唯一return-rework，并用安装控制器现有“原项目绝对测试命令→保持原工作区串行”的规则保证当前任务workspace.eligible=false，不建立worktree/自动commit，不变更设置或解除保护，不重复Git元数据动作。B01-01accepted仍有效；B01-02冻结协议不变。当前只跟进新子任务，禁止重复派发或恢复被拒会话；详见最新检查点和执行记录。

**08:45 最新：B01-01已accepted，当前跟进B01-02 `20261115-084535-d86b5a`。** `083042-c35b70`于08:40:17 completed/settled，08:41:36经controller独立验收c1-c4全部pass（12项全套/逐节点/倒序及独立lifecycle/preloaded/bootstrap-failure均通过），计数1保留。不要继续等待该已接受任务。已先实测Alembic依赖和显式连接upgrade/stamp/backup可行，冻结新协议`docs/superpowers/plans/2026-11-15-B01迁移底座分步与冻结验收.md`，08:45:35派发迁移核心（26表固定基线、旧库结构核对、未知拒绝），仍固定WorkBuddy/deepseek-v4.1-flash。quiet wait会话28214；丢失则`dispatch_task.py --wait-task 20261115-084535-d86b5a`。B01-03启动/备份恢复尚未派发，B01全批/G0仍未通过。旧失败/取消不抹除；无提交推送部署。

**08:30 当前应跟进的任务：`20261115-083042-c35b70`**，是`081222-187e38`的受支持唯一rework子任务，同WorkBuddy/deepseek-v4.1-flash。父任务因自检递归产生358进程，主脑经精确停测试树及正式cancel入口停止失控执行，已cancelled/settled并return-rework计数1；不要恢复父会话。核心简化底座已独立通过即时清理/外部guard/预加载拒绝及DB/API/FK，当前只修自检递归/参数错位/异常bootstrap恢复，不重新规划架构。沿该子任务等待，终态settled后按冻结c1-c4验收；通过即继续B01迁移。详见`docs/全功能验收记录.md`最后一节。旧各项状态均为历史，不重复派发。

**08:12 最新授权任务：** 用户要求继续且派发前先评估可行性，Codex已完成普通驱动/真实提交/每测试重建库/立即清理和pytest路径恢复的抛弃式实测，均通过。冻结设计与验收见`docs/superpowers/plans/2026-11-15-B01测试底座可行性与冻结验收.md`。真实任务 **`20261115-081222-187e38`** 已派发（WorkBuddy/deepseek-v4.1-flash，medium，新会话），正在quiet wait。优先跟进该任务，不重复派发，不附着旧终态任务。主要简化是正常commit，下一测试重建私有库；预加载app直接拒绝，不认领旧路径，不支持重复pytest.main成功。按冻结c1–c4验收，不交付后增加非必要条件。旧三任务的blocked/失败/计数均保留。

**08:04 最新终态：** 额外授权任务 **`20261115-070441-ce7b72` 已 completed/settled，独立验收仍不通过并已 blocked**（08:04:34 +08:00）。完整套件12通过、逐节点与倒序通过、原有钩子身份恢复通过；但合成预加载应用复现证明底座会认领并在退出时清理调用方原有目录，标记文件被删除。未对真实数据复现。实际还修改了生产`backend/app/core/db.py`及新增helper，均未通过接受。详见`docs/B01-01额外授权整改验收_2026-11-15.md`与`tmp/b01-authorized-independent/evidence.json`。不要继续等待这三条已终态任务，不重复派发、不使用新记录rework_count=0自动再试。底座安全设计需明确调整决定；不要在预加载app的长驻进程运行当前harness。全部原始失败、blocked与历史计数保留。

**07:04 授权增补：** 用户已对上一轮明确询问回复“授权，继续任务”，允许仍由 WorkBuddy/deepseek-v4.1-flash 按独立报告做一次额外整改/设计简化。真实新任务 **`20261115-070441-ce7b72`** 已派发（新原生会话；medium 路由预览通过；当前 quiet wait）。原两任务的失败、blocked 和整改 1/1 保持不变。优先跟进这个新任务，不再附着已终态的 `061159`；不再次派发同项。此次若失败，记录并升级，不据新记录无限自动整改。输入、快照和验收边界见 `docs/全功能验收记录.md` 最后一节。

原整改任务 `20261115-061159-f8aedf` 已于 **2026-11-15 06:58:06 +08:00 failed 且 settled**，07:01:27 +08:00 已通过 controller `review_task.py --block` 记录 **blocked，整改 1/1**。下文“running”均为先前快照，不能据此重复等待、恢复或派发。

本轮 Codex 已独立检查实际文件并运行指定命令，得到 **12 passed、1 failed**（中文路径 JSON 编码）；额外探针证明 pytest.main 返回后三个 Pydantic 原有钩子被删除而非恢复，仍有批量清 app 模块等底座缺口。DB-only、API 可见性、API/全局工厂提交隔离定向检查通过，不能抵消完整验收失败。

原始执行失败为一次持久记忆 Write 被 protected_path 拒绝，原会话已关闭；不得绕过拒绝。没有派第三轮，没有推进下游，也没有接管业务实现。**下一步需要用户明确决定是否允许额外整改或设计调整；没有新授权时保留 blocked。** 模型仍固定 WorkBuddy/deepseek-v4.1-flash，不自动更换或修改权限。

完整报告：`docs/B01-01独立验收_2026-11-15.md`；项目进度：`docs/全功能验收记录.md`；逐条件独立证据与日志：`tmp/b01-independent-20261115/evidence.json`。当前 HEAD 仍为 `9c0c3965f2a3aaa704af80adb4998c387b0d403e`，首轮前快照所列六个源文件哈希均保持一致，无提交、推送或部署。

## 1. 已获批准的目标与权限

用户已批准按以下v3.1方案实施，并要求Codex负责跟进、拆分、派发和独立验收，普通实施细节自行决定，重大变更再询问：

- 功能与接口方案：`docs/superpowers/plans/2026-11-15-全功能完善实施方案.md`。
- 批次、前置条件与独立验收：`docs/superpowers/plans/2026-11-15-Model-Desk实施批次与验收.md`。
- 首次静态评估：`docs/现有方案可行性评估_2026-11-15.md`。

目标是完成29项功能对应的16个工作包及15个交付批次，不是仅输出方案或完成首项就停止。按依赖继续推进可执行任务；缺学校样本、规则、应用模型服务或共享部署条件的项如实标受限。

执行端固定WorkBuddy，模型固定 `deepseek-v4.1-flash`，候选ID为 `workbuddy-deepseek-flash`。不静默换模型或改用Codex内部子代理；业务实现和整改交给WorkBuddy，Codex独立检查实际文件并运行必要验收。用户允许主脑判断是否需要WorkBuddy子智能体，但安装流程仍要求精确身份的独立实测证据与任务收益；当前该身份未通过嵌套能力门，不启用、不修改策略来绕过。

保留本机授权、范围、预算、并发及工作区已有未提交内容。**没有Git提交、推送或部署授权**，包括执行器收尾或工作台自动生成提交的隔离工作区流程。不要reset、清库、覆盖用户改动或把当前HEAD当作全部现状。

本轮之后无需再次请求批准同一份整体方案。学业数据位置、真实学校登录/个人材料处理、项目运行时外部模型服务和正式共享部署等重大决定，仍按方案在对应阶段落实；开发用WorkBuddy账号不等于应用获得了LLM/embedding接口。

## 2. 本机Model Desk必遵流程

首次工具动作先读取协作开关，不自动启动服务或派工：

```powershell
& 'C:\Users\YU\Documents\ChatGPT\multi-agent-collaboration\.local-worker\venv\Scripts\python.exe' 'C:\Users\YU\Documents\ChatGPT\multi-agent-collaboration\.local-worker\workflow_settings.py' --status
```

新对话首次回应前再运行同目录 `collaboration_status.py --project 'C:\Users\YU\Documents\ChatGPT\毕业设计'`，展示实际user_signal.text，并区分只读预检与模型实际连接。真实派发前重查开关、候选及保存的Agent。不得读出账号密钥。

安装指南目录：`C:\Users\YU\.codex\model-desk-workflow-guides`。按操作读取 `efficiency.md`、`dispatch.md`、`limits.md`、`review.md`；需要等待/通知时读 `waiting.md`；嵌套读 `delegation.md`。工作台记录只能由controller CLI/API维护，禁止手改 `.model-desk`。默认搜索排除该目录。

每次真实派发向用户给真实task_id，B编号不等于真实任务编号。执行结束且controller settled后检查文件、跑最小有效独立验收，每条criterion有独立证据，再通过 `review_task.py` 记录accept/rework/block；执行器的“已完成/测试通过”只是待验证声明。最多一次自动整改，第二次不通过记block，不能换个新任务名称无限重试同一问题。

此前模型列表的simple/无命令说明与实际端点预设存在差异：路由预览实际使用WorkBuddy原生开发工具，并显示endpoint复杂度上限complex；首轮工具调用也包含命令尝试。新对话根据当前运行时和工具证据判断，不能仅凭旧说明断言无命令，也不能将“工具存在”视作能力已经验收。没有修改设置。

## 3. 真实任务与当前状态

| 任务 | 编号 | 已确认状态 |
|---|---|---|
| B01-01 后端隔离测试底座首轮 | `20261115-060228-a5403d` | executor completed且settled；Codex独立验收未通过，已在工作台return-rework，整改次数1 |
| B01-01 唯一整改轮 | `20261115-061159-f8aedf` | 本次最后只读查询仍显示running、controller pending；未验收，未确认测试结束 |

**从原整改任务开始跟进，不再次派发B01-01。** running只是记录状态，不能证明原生进程正在取得进展；若长时间不变，按现有诊断/恢复路径核实，不因静默取消或重发，不把未知结果当失败后自动再跑。

可只读查询（不发模型请求）：

```powershell
& 'C:\Users\YU\Documents\ChatGPT\multi-agent-collaboration\.local-worker\venv\Scripts\python.exe' 'C:\Users\YU\Documents\ChatGPT\multi-agent-collaboration\.local-worker\workflow_assist.py' packet --task '20261115-061159-f8aedf' --project 'C:\Users\YU\Documents\ChatGPT\毕业设计' --json
```

需要继续本地等待时使用 `dispatch_task.py --wait-task 20261115-061159-f8aedf` 附着原任务，不创建任务。旧Codex工具会话ID不必也不应在新对话复用。没有为该任务建立已验证的后台通知订阅；不能声称结束回复后仍会自动跟进。通知绑定原聊天/责任身份，新对话不得自行伪造或改写原owner。若工作台拒绝跨聊天验收/通知，保留拒绝并报告所需受支持交接操作，不绕过，也不重新派发来制造新owner。

用户已要求在新对话继续，可以在受支持流程内查询、跟进及验收原任务，并派发验收通过后的新任务；这不是授权修改原工作台所有权字段。

## 4. 首轮独立验收发现与整改标准

首轮新增 `backend/tests/conftest.py` 和 `backend/tests/test_test_isolation.py`，没有修改生产代码。执行器声称7 passed，但controller未确认自测退出证据。

Codex独立检查得到：

1. 使用DotEnvSettingsSource拦截器阻止任何实际dotenv内容读取，运行七项自检均通过，但记录到首次尝试 `.env`。原因是先import config再修改Settings.model_config，已晚于模块级settings初始化；第一项测试也可能更早import config。
2. 在新进程单独运行 `test_committed_row_is_visible_here`，同样安全拦截dotenv读取，出现 `OperationalError: no such table: user`。表初始化错误依赖之前运行过client测试。
3. db_session的外层事务不覆盖client使用的独立SessionLocal连接；需证明API/全局session提交不会泄漏到下一测试，且测试准备数据能被API看见、不会锁库。
4. bootstrap环境变量/sys.path/Settings改动及临时目录清理应在pytest结束时可靠恢复，不能只依赖解释器退出。

已将这些观察通过review_task写入首轮退回记录，并发送唯一整改任务。整改提示文件：`tmp/b01-test-foundation-rework.md`。原始任务和路由：`tmp/b01-test-foundation-task.md`、`tmp/b01-test-foundation-routing.json`；首轮前工作区/相关源码哈希：`tmp/b01-before.json`。

整改终态后先读实际conftest，确定不会读取真实.env，再运行验收；不能不检查就直接启动可能不安全的测试引导。所需证据：首次导入前抑制dotenv且检测能抓到回归、DB单节点新进程可运行、乱序无依赖、API/全局连接commit不残留、外键开启、pytest.main返回后配置和临时资源恢复。未达到全部标准则不能批准B01基础，也不能因首轮7 passed而跳过。

## 5. 实施基线及下一步

分支 `feat/f1-frontend`，本轮前HEAD为 `9c0c3965f2a3aaa704af80adb4998c387b0d403e`。大量前端、后端、文档未提交改动早于派工；首轮前快照和实际git status是判定依据。未跟踪的 `backend/tests/` 为本轮WorkBuddy产物，不能当作已验收。

新对话按顺序：

1. 读本说明和v3.1两份方案，核对现状及原整改任务；不重做大范围全项目审计。
2. 若仍running，沿原任务等待/诊断；若已终态，等待settled再独立验收，记录真实结论。
3. 若本次整改仍失败，记录block；由Codex评估所需重大调整，不自动派第三轮同义重试或接管用户指定给WorkBuddy的全部业务实现。
4. 若通过，进入B01剩余Alembic/旧库基线子任务，再按B02认证私域等依赖推进。下一批要基于当前已验收文件，而不是丢弃未提交内容的新HEAD副本。
5. 每批更新项目内执行进度与验收记录，证据链接回真实工作台task_id。功能/工作包复选框只勾已完整验收项，不把首个小任务通过算G0或全功能完成。

没有持久化Model Desk阶段或全功能goal记录；不能假设它们已建立。首批只有上表两个真实task。若引入stage/goal，先按 `stages.md` 采用受支持控制器命令和真实先决验收证据，不手工制造记录。

## 6. 等待中断及设置已处理

连续调用相同write_stdin等待曾触发magpie的循环回复检测，导致Codex回合停止；WorkBuddy任务并未因此取消。随后已通过实际界面关闭并看到“已保存”：**magpie → 设置 → 模型 → 回复 → 停止循环的回复**。它不是Codex或Model Desk设置，早前错误路径已纠正。

关闭该检测不构成自动后台跟进机制。优先在原任务上使用受支持的本地等待，减少重复轮询；完成通知只有身份/诊断/监听已确认才可承诺。不要为避免等待另建重复任务。
