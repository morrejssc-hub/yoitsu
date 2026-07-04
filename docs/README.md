# Yoitsu — 设计文档

> 研究底座:观察 LLM agent 在**自主委派**下**涌现的协作结构**。
> 本目录是设计正典(Gen-2 **目标设计**,非 as-built);实时进度/决策见 auto-memory(`~/.claude/projects/-root-yoitsu/memory/`)。

## 迁移状态(唯一状态源;其余文档不再各挂横幅)

更新于 2026-07-05:

- **预算经济(A2 衬底最新层)**:`BudgetLedger`(trenni/ledger.py,按 task 血统开账户、生命周期与 scriptio 解耦,守恒构造成立,journal 落 `agent.job.ledger` 事件可 replay)+ **settle-join**(join 触发 = 直接 children 子树全部静默,与 reclaim 同谓词;读半成品板/部分回流/KNOWN RACE 一并关闭)。真机验证:B 为全树硬约束(slack 4–9.5%),守恒 delta=0。对照臂开关 `HARNESS_LEDGER_RECLAIM=0`(搁浅经济)。体检仪器:`harness.ledger_audit` + `harness.gauge_audit` + `harness.reentry_forensics`。
- **M3 跨轮反馈通道已开**:`harness.failure_feedback`(纯机制事实注入,含病灶末态事实块,禁词表测试)+ `harness.probe_m3` 配对驾驶器。首个干净结果见 `m3-probe-and-refund-2026-07-04.md` §2.5。

以下为 2026-07-02 基线:

- **已迁移可运行**:palimpsest 单元(单一 capability 流水线:git_workspace / cleanup / shared_dir / corpus)、瘦 trenni(8 模块,含 join rehydration)、harness + experiment-evo(mock 一轮端到端)。
- **已落地的 A2 衬底**:`SpawnedJob.shared_root` 字段 + 注入链(spawn 时生成/继承根 → `YOITSU_SHARED_ROOT` env → `ctx.resources['shared_root']` → cap 消费,v1 §11.1);`SharedDirCapability`(共享板 = 目录,buffer-and-flush,`file.flushed`/`file.ready` 事件,全局单调 flush_seq);统一文件操作 `read_file`/`write_file`/`list_files`(前缀路由 `shared/` → 协调板);`GitWorkspaceCapability`(pins repo_root);`CorpusCapability`(语料只读物化进 `repo/corpus/`);credit clamp(spawn 扣 spawn_cost、父预算按子树分配并留自保、叶子 amount 地板 = role.min_cost);可重入父(palimpsest 判回齐、join job 类型已删,v1 §11.4);终局回合(架构 §2.8);法证 §4.4 任务端到端真机跑通(真 LLM)。(superseded:kv_get/kv_put/kv_list 专用工具、VersionedLocalFsKvBackend、on-disk version sidecar、sha256 键名、kv/ 缓存目录。)
- **尚未实现**:local 路 role_reader(叶子地板在 local 恒 0,§11.7 标定项);context fn 边界纪律(sandbox + 树内隔离域,架构 §2.7);evo meta 层 / grievance 通道 / validation 闸(M3 treatment,机制未设计)。
- **已废弃**:weighted-reference-count 终止(2026-07-01,改为中心持句柄 + 日志恢复);独立 blob CAS(ADR-0015:code-like 归 git,共享中间结果归共享板,大块以 URI 引用入事件)。
- 提交信息中出现"符合新 palimpsest 定义"或"全绿"等字样,**不等于**相应架构已实现或对齐。

## 目的

真实目标是 **自主委派涌现结构**——当 agent 能自决 spawn/kill 子 agent、连成什么图由它自己运行时决定,会不会长出我们**没 author** 的协作结构。不是复刻产线式 orchestrator-worker(那是工业界主流、不难);要的稀薄之物是**结构本身的涌现**。

**方法论:涌现不在裸系统里"自然"发生,得搭仪器**(像 Bénard 对流胞要 held 住温度梯度)。每个"涌现必要条件"都被 clamp 成受控变量;clamp 完只剩**一个拧不动的旋钮**=LLM 有没有能力利用这个梯度。那一个未知,就是研究问题;其余全是把它孤立出来的脚手架。null 也 informative(精确定位能力缺口)。

## 这一版的目标任务(v1)

给**最小机制**(单一通用 role + spawn + 可重入父 + 共享板 `shared/` 软图 + 紧 credit)+ 一个**超线性单节点成本**的任务,赌 agent 在共享板上自长出 **memoization**(算前查、算后贴)以及让互不相识的兄弟节点**互相找到结果的寻址约定**。**寻址约定 = 主因变量。**

- **主任务**:植入式"调查 / 取证"合成(~200 doc,答案=植入事实链,GT 可机判;超线性来自上下文退化,叶子是 LLM 最强项)。
- **control**(冻 evo)**vs treatment**(开 evo meta 层)= schema 熵是否收敛。

铁律:**原语只能是 mechanism,协调 policy 必须 agent 自搭**;条件是仪器不是彩票。详见 `experiment-v1-emergent-memoization.md`。

## 阅读顺序

1. **`palimpsest-architecture.md`** — 概念层:名词(palimpsest/scriptio/trenni)、credit、spawn/done、存储分层(eventstore 衬底 + git/KV 两个 capability)、组合 workspace、§2.5 单一通用 role。
2. **`experiment-v1-emergent-memoization.md`** — v1 实验:目标任务、给什么(apparatus)、超线性经济学、硬图/软图、bilevel=一个 role 两个层、预测涌现、度量、informative null、§11 衬底决策。
3. **`dag-convergence-experiment-design.md`** — ⚠️ 已被 v1 取代,留作历史(部分基建坑记录仍有参考)。
