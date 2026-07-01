# Palimpsest 委派架构(Gen-2 设计共识)

> **[Gen-2 TARGET 设计 — 非当前代码的描述]**
> 本文件是 **Gen-2 目标架构设计**,不是对当前实现状态的描述。当前代码处于迁移中途:palimpsest 单元(scriptio + job-control I/O)已迁移并可运行;但 trenni(编排器)尚未迁移,credit 守恒 / weighted-reference-count 终止 / 可重入父 / 共享 spawn-tree KV root / v1 任务 harness 均**尚未实现**。提交信息中出现"符合新 palimpsest 定义"或"全绿(分包)"等字样,**不等于**相应架构已实现或对齐。

> 2026-06-30 设计对话定稿。本文是「自主委派涌现结构」实验的概念层设计:名词、spawn/done 机制、存储划分、workspace 模型。
> 它在 `agent-unit-architecture`(实现日志)之上一层,并**修订其中的名词**(见 §1)。WIP 闭环部分**暂缓**,见 §8。

---

## 0. 路线选择:A —— 涌现活在 spawn 拓扑

自组织文献收敛到 stigmergy/blackboard(不直连、读写共享环境 + 单写者 + 命名空间隔离),其根因是**成员匿名/联邦**——没有对方引用,只能间接寻址。本系统**不具备**这个约束:父亲亲手 spawn 子,持有引用;且**没有空闲单元、没有认领**——所有 palimpsest 必须被显式启动,"认领"无主语。

因此**不引入认领市场**。涌现结构来自 **spawn 拓扑**:palimpsest 自决 spawn 什么 role、连成什么图。不 cargo-cult blackboard 的身份/防伪机器(那解的是我们没有的问题)。只保留两条会真正迁移的纪律:**客观裁决(判官)** 防退化,**有界执行单元(credit/超时)** 防发散。

> 反面教材:直接委派(orchestrator-worker)是工业界主流(LangGraph/CrewAI/AutoGen/Swarm/Claude subagent),不是没人做、也不难。自组织语料"没有直接委派"只是因为那批项目刻意不要 leader。**我们要的稀薄之物是「涌现的委派结构」,不是「直接委派」本身。**

---

## 1. 名词(去歧义重定义)

| 术语 | 指代 | 关键性质 |
|---|---|---|
| **palimpsest** | 合并了 job control 的**持久单元/连续体**(旧文档/旧 memory 里叫"一次性子进程"的那个词,**含义上移**) | 拥有 role、credit、workspace 血缘;**跨 fork-join 存活**;由一串执行层叠成 |
| **scriptio** | palimpsest 的**一次短暂执行** = 一个 subprocess 生命周期(可叫"执行层") | 易逝;fork-join 的父 = 同一 palimpsest 的 scriptio_前 + scriptio_后,靠 context 重建桥接 |
| **subprocess** | 一个 scriptio 的 OS 级实现(`palimpsest container-entrypoint`) | 纯机械底座,不再承担逻辑指代 |
| **workspace(组合目录)** | 交给一个 scriptio 的**完整自洽视图** = `.yoitsu/` + `repo/`(worktree)+ `artifacts/` | 每 scriptio 现装现弃;**组合根本身不版本化** |
| **backing store(背衬存储)** | workspace 背后的持久真相:evo bundle(git)、blob 库、事件日志 | 跨 scriptio 存活;单写者纪律落于此 |
| **credit** | 可委派的守恒**工作强度额度**(token/迭代曲线和,起步用 token) | spawn 时劈分;归零=资源上限触发;委派句柄归还=终止信号 |
| **assemble / harvest** | orchestrator 物化 / 收割一个 workspace 的两个动作 | 见 §6 |

> **停止使用"实例"**——它把「连续体」和「单次执行」混成一个词,正是歧义源。连续体=palimpsest,单次执行=scriptio。
> scriptio 是抄本学里"羊皮纸上一层文字"(scriptio inferior/superior)的本名,贴项目命名调性;嫌生僻可用"执行层"。
> **palimpsest 本义=被反复擦写、承载多层文字的羊皮纸**,恰好就是"跨 fork-join 存活、由多次执行叠成"的连续体——用在单元上比用在 subprocess 上更贴。

---

## 2. spawn / done 机制

### 2.1 credit = 两个 facet:守恒 handle + 可烧 amount

父 palimpsest spawn 子时,**劈一块 credit 给它**。但 credit **不是一个数,是两个 facet**——spawn 时一起劈,终止时分开结算。早期把它们混成"一个守恒量"会让终止检测坏掉(见下):

| facet | 语义 | spawn | 终止 | 承担 |
|---|---|---|---|---|
| **handle(权重)** | 守恒 WRC token | 劈分(给子一份、自留一份),和恒定 | **全额归还**,与烧了多少无关 | 终止检测 |
| **amount(额度)** | 可烧资源(token/迭代曲线和,起步用 token) | 按分配判断劈给子(可给 0) | 剩多少是多少(可能=0) | 递归控制 + 深度有界 + 资源上限 |

三件事按 facet 归位:

1. **递归控制(amount)** —— 给多少额度由父决定;给 0 = 叶子不准递归;不给同 role = 不能自我 spawn。
2. **深度有界(amount)** —— 额度耗尽自然终止,**取代武断的 `max_spawn_depth`**(那是创可贴,非设计)。
3. **终止检测(handle)** —— 加权引用计数:委派 handle 全部归还 = 全树静默 = done。

**为什么必须拆:** WRC 要 handle **守恒**(全额归还才回得满);资源要 amount **被烧**(一跑就减)。同一个数不能又守恒又被烧——子跑完只剩没花的,若只还没花的,烧掉的凭空消失、根永远回不满、终止检测坏掉。拆开后 **handle 归还骑程序性轴(§2.6)**:子**程序性**终止就全额还 handle,哪怕语义自爆、零产出 → **终止对语义质量鲁棒**。

**allocation 只落在 amount 上:** WRC 对任意守恒劈分都正确(**终止检测对分配质量鲁棒**,§2.2),故 handle 劈分**不需聪明、agent 零负担**——**父自留非零份、余量在 k 子间均分**(切勿父留 0:子未还时父会假性 done;"均分"是示意非 spec,守恒才是 spec);需要聪明的是 **amount 的劈分**(难子问题给多预算),走 §2.2 的分层。注意 **0-amount 的强制叶子仍拿非零 handle**(否则还不了、WRC 坏)——这就是 handle 与 amount **必是两次独立劈分、不能同比例**的原因。

理论根:**Dijkstra 扩散计算(spawn)+ Dijkstra–Scholten 终止检测(join/done)**。加权版 race-free(守恒、只加、乱序安全),**孤儿可侦测**(缺一块 handle = 某子树卡死)。

### 2.2 credit 的关键纪律:enforcement 永远系统硬来,allocation 才可 agent 介入

- **执行(资源上限 + 守恒)是正确性属性,绝不押在 LLM 可靠性上**:运行时在归零时杀进程、运行时保证守恒。agent 从不"做"执行。
- **分配(给每个子多少)** 才是唯一可能加 agent 负担处,且**只在做成"显式报数字"时才有负担**。规避:
  - **不让 agent 报基数**——LLM 是基数白痴、序数高手,且分配判断**本就潜伏在"分解"动作里**(决定 spawn 谁做什么,已隐含谁大谁小)。
  - **分层**:① role 默认档(系统按 role 发预算,常见路径 **agent 零负担**)→ ② 可选序数微调(agent 说"这个是难点",系统翻译成数字)→ ③ 系统**钳制 + 守恒 + 自留**(超发自动钳到"剩余减地板",agent 永不碰算术)。
  - **先上 role 默认档**:终止检测对分配质量**鲁棒**(守恒与分配聪不聪明无关),所以可先发笨版,测到浪费再加序数微调,**永不上"agent 报数字"档**。
- 原则:**agent 的认知本身是稀缺额度**。研究靶子是涌现委派结构,不是涌现预算术——别把 agent 注意力花在 credit 算术(管道)上,留给"谁该被委派、做什么 role"(结构)。

### 2.3 fork-join = 退化特例

spawn 自动附加"等子 palimpsest 全部终止"条件;**父的延续不是挂起的进程,而是一个新 scriptio**——从背衬存储重建 repo 状态 + 注入子结果。父前后两个 scriptio、同一 palimpsest。现有 join rehydration 即此:读半在 `palimpsest/job/event_log.py`,注入在 `trenni/local_orchestrator.py` 的 `_rehydrate_join`。

**handle 账记在 palimpsest(连续体)上,不记在 scriptio 上。** 子还回的 handle 进父 **palimpsest** 的账(orchestrator 持有);父一次次重入只是同一 palimpsest 的多个 scriptio 去查 / 再劈这个账,**WRC 对重入完全无感**(只对连续体记账)——这是 §1"父 = 同一 palimpsest 的 scriptio_前+后"在 credit 上的兑现。于是一个 scriptio 程序性结束有两种,靠父 scriptio 的**控制输出**区分:

- **yield**(palimpsest 继续:还等子 / 会再入)→ handle **留账不上还**;
- **terminal**(palimpsest 完成:自评 done、无 outstanding 子 handle)→ handle **全额上还**祖父。

两个 backstop 保证"会停"不押 LLM:① **amount 兜底**——每次重入烧一笔 amount,归零 = 强制 terminal,**重入次数被 amount 有界**(可重入父不发散的根保证);② **假 done 不泄漏**——父带烂结果宣 terminal 仍还 handle,judge 拒的是**结果(语义)** 不是**终止(程序性)**,拒绝作为语义失败上抛(§2.6 两轴解耦)。**fork-join(等子全部终止)是这套可重入机制的退化特例**(§2.5、v1 文档 §11.4)。

### 2.4 判官 = 外部 done 权威

LLM 不可靠自终止(AutoGPT 式无限繁殖即反例),故 done/收敛由**客观 scorer 门控**。真实-LLM 阶段宜用 **quorum + judge-survivors**(凑够 k 个终止→判官在幸存者里挑→杀其余),而非脆弱的 join-all(一个 hung/崩的子拖死整个 join)。

### 2.5 单一通用 role(最简形态)

本单元只有**一个通用 role**,**不分 planner/actor**(后者是旧 factorio evo 遗留;预先拍死"谁分解、谁执行"会抹掉本该涌现的分工)。role 定义不变,行为由 **scriptio 的装配上下文**特化:

- 装配「任务块 + credit」→ 干活,撞到装不下就 spawn 分裂(work / split)。
- 重建为父(可重入,§2.3)装配「子结果」→ 整合或续传(join / continuation)。
- (实验 treatment)装配「grievance + 留出结果」→ 提议改 evo(meta 层,见 v1 文档 §7)。

> 三种"角色"是同一 role 的不同装配,不是三个 role——差异在 context fn 装配什么,不在 role 分类。§2.2 的"role 默认档"随之退化成单一默认预算,分配靠父的序数微调。**imposed 的是层与仪器,emergent 的是层内的角色分化(谁专做什么由约定漂出,不由系统预定义)。**

**塌不掉、且本就不是 role 的只有系统基建**:done 权威 / scorer(§2.4,客观门控,防不终止)。它是基建,不是会被涌现出来的角色。

### 2.6 终态两轴:程序性 vs 语义

> 吸收自旧 `yoitsu-v2` 的 ADR-0020(Reconciled Job Terminal State)+ ADR-0019(Role Output Authority),**去掉已死的机制**:podman supervisor 层塌进"subprocess 干净退出",repo-authoring/live-runtime/analysis 角色三分在单一通用 role(§2.5)下作废。留下的是两条架构不变量。

一个 scriptio 的"终态"**不是单条事件**,是两个正交轴的合取:

| 轴 | 是什么 | 谁权威 | 驱动 |
|---|---|---|---|
| **程序性(procedural)** | finalize 成功 + subprocess 干净退出;orchestrator harvest 确认(§6) | 系统 —— **事件日志是因果权威** | job 终态 + **credit 终止**(§2.1) |
| **语义(semantic)** | agent 声称完成 / 自爆无法完成 | **外部 done 权威**(判官 / scorer,§2.4) | 收敛判定 + 父的 重 spawn / 接受 / 上抛 |

三条纪律:

1. **agent summary / 文本 ≠ 终态证据。** 它是模型叙述;"是否 spawn 了 / 是否落盘了 / 是否真完成"一律回事件日志查。**"agent 完成 ≠ job 成功"。**
2. **credit 只骑程序性轴。** 句柄归还发生在**程序性**终止,与语义成败无关 → "自爆"(程序性成功 + 语义失败)credit 照常回流、**不泄漏**、**终止对语义质量鲁棒**(呼应 §2.2:enforcement 永远系统硬来)。父**另外**读语义轴决定后续。两轴解耦,credit 守恒 与 协调决策 互不纠缠。
3. **权威产物只在 harvest / flush 时由 orchestrator 确认**(§5 单写者、§6 harvest)。scriptio 在 workspace 本地的写(local KV、`artifacts/`、side 文件)**不是**权威结果,直到被收割 / flush。**"某处存在一个文件" ≠ "产出成立"**——这是 ADR-0019 在新架构下唯一存活的纪律(authoritative-vs-scratch),它把"哪里算数"收敛到单写者的 harvest 一处。

---

## 3. 存储三分(按访问模式切,不按"要不要 git")

| 面 | 东西 | 归谁 | 为什么 |
|---|---|---|---|
| 演化的文本树 | evo bundle、deliverable、边界 I/O | **git** | 要 diff/history/branch,git 甜区 |
| append-only 事件 | 事件日志(JSONL) | **不进 git** | 高频追加,git 快照模型是错的访问模式 |
| 不透明大块 | 只读报告 / 大文件 / 二进制 | **内容寻址 blob 库**(`blobs/<sha256>`),它面只存 hash | git 的难功能(diff/merge/history)对它们无意义 |

"二进制不好落 git"的顾虑在此自解:它们恰是**唯一不需要 git 难功能的东西**,放 git 外零损失;你只实现 git 最底层那**一个**原语(`hash→bytes`,~20 行),**不重写** history/diff/merge。

---

## 4. workspace 模型:组合目录 = 背衬存储的一次性物化视图

**交给一个 scriptio 的是一个完整组合目录**(实例视图自洽),repo 降级成其中**唯一的 git 子目录**:

```
<组合根/scriptio cwd>     ← 非 git repo,一次性脚手架
├─ .yoitsu/               ← 控制面:规范/要求/关联 evo(repo 外,可见,零污染)
├─ repo/                  ← 目标 repo 的一个 git worktree(唯一版本化子树)
└─ artifacts/             ← 写入槽 → 收割时进 blob 库(repo 外,零污染)
```

设计要点:

- **组合根本身不版本化**,是一次性脚手架;唯一 git repo 是 `repo/`。`.yoitsu`/`artifacts` 是非版本化根里的普通文件,各有自己的背衬存储。**别**把组合根做成含 submodule 的 git repo(把两条血缘缝回一起,重且无收益)。
- **两层**:持久的是**背衬存储**(evo/git、blob 库、事件日志),易逝的是**组合视图**。这与"fork-join 父是重建的"同构——重建的父会从背衬存储**重新装配**一个新组合目录。
- **artifact 污染问题自解**:artifacts 在 `repo/` 之外,污染不了那个唯一的 repo。
- **"系统缺个 .claude"的别扭自解**:组合根**就是**工具想要的 project root,而它**自带**控制面,repo 子目录保持干净。

> 工具摩擦(唯一代价):git/Claude-Code 类工具默认 `cwd==repo 根`。让 agent 的 git 操作在 `repo/` 里发生(cwd 设 `repo/`,或 `-C repo`,或组合根当 project root 让工具向上找到 `.yoitsu`)。这是 assemble 时写一次的确定性逻辑,非运行期负担。

---

## 5. 单写者纪律

跨 eventstore 与 git 复用同一条纪律:**模块/orchestrator 是单元唯一对外写入者**。agent 产内容,**orchestrator 落 commit**(避免 git 并发 index lock,也避免靠 agent 自觉提交带来的不确定性)。这与 spawn 的 record-then-act 自带边盖章一致。

---

## 6. assemble / harvest 步骤

**assemble**(scriptio 运行前,orchestrator):

1. 开一个临时组合根(scratch,**非 git repo**)。
2. 挂 `repo/` worktree:新 palimpsest 从 base ref;join 延续从**上次收割存的 commit**(父 repo 状态由此续上)。
3. 从 evo bundle 投影 `.yoitsu/`(本 role 的 role/prompt/tool/context),只读为主。
4. 建空 `artifacts/` 写入槽。
5. 注入 context:新 palimpsest = goal + 所授 credit;join 延续 = 额外把子 palimpsest outcome(从事件日志重建)注入 `.yoitsu/`。
6. cwd = 组合根(工具 project root),git 操作指向 `repo/`,credit 预算入进程 env。

**harvest**(scriptio 正常完成时,orchestrator):

1. 读该 scriptio 的终止事件(record-then-act,已落盘)。
2. **orchestrator** 把 `repo/` worktree 提交(单写者),commit ref 记入血缘。
3. `artifacts/` 内容寻址进 blob 库,hash 记入血缘(repo 外)。
4. 若 `.yoitsu` 被演化(少见)→ 写回 evo 存储。
5. **归还委派句柄 / 未用 credit**;若结束了一个 fork-join,标记父 palimpsest 延续就绪 → 触发一次新 assemble(下一个 scriptio)。
6. 丢弃组合根。

> 异常终止(credit 花光 / provider 不可用 / 崩溃)的收割与 **WIP 闭环**见 §8,**本轮暂缓**。

---

## 7. 理论根 / 参考谱系

- **spawn/done**:Dijkstra 扩散计算、Dijkstra–Scholten 终止检测、加权引用计数(分布式 GC);Contract Net(1980,认领式委派的先例,本系统不用)。
- **LLM 时代 done 是退回未解决的真问题**:AutoGPT/BabyAGI 不自终止(反例);可跑系统都把 done 交外部权威——AutoGen(termination condition)、LangGraph(END sink)、Anthropic multi-agent research(orchestrator 决定够不够)、DyLAN(评分剪枝+early-stop ≈ 我们的判官)。
- **拓扑研究 baseline**:MacNet/DyLAN(chain/tree/graph 拓扑对协作的影响),对应"DAG 收不收敛"。
- 这些 LLM 侧具体机制凭记忆给框架,**精确引文待核**(可后续跑 deep-research)。

---

## 8. 开放问题(本轮暂缓,待用户再想)

- **WIP 闭环**:scriptio 有两种终止——`completed` 与**未完成**(credit 花光 / provider 不可用 / 崩溃 / 硬迭代上限)。未完成态需捕获成 WIP,但 **WIP 现在是只进不出的 sink,会越积越多**。已讨论的方向(未拍板):typed reason 显式化、"WIP=未归还委派句柄"让终止不变量在树边界强制处置、轮末默认写销+按 run 归档、deadline/超时兜底、resume=join 延续的同一操作。**用户要再想,先不实现。**
