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

### 2.1 credit:一个守恒量,管三件事

父 palimpsest spawn 子时,**劈一块 credit 给它**。这一个量同时承担:

1. **递归控制** —— 给多少额度由父决定;给 0 = 叶子不准递归;不给同 role = 不能自我 spawn。
2. **深度有界** —— 额度耗尽自然终止,**取代武断的 `max_spawn_depth`**(那是创可贴,非设计)。
3. **终止检测** —— 加权引用计数:委派句柄全部归还 = 全树静默 = done。

理论根:**Dijkstra 扩散计算(spawn)+ Dijkstra–Scholten 终止检测(join/done)**。加权版优于裸版,因为它**race-free**(守恒、只做加法、乱序安全),且**天然兼任资源预算**(每次 spawn 烧钱,本就需要"还能 spawn 多少"),还让**孤儿可侦测**(缺一块句柄=某子树卡死)。

### 2.2 credit 的关键纪律:enforcement 永远系统硬来,allocation 才可 agent 介入

- **执行(资源上限 + 守恒)是正确性属性,绝不押在 LLM 可靠性上**:运行时在归零时杀进程、运行时保证守恒。agent 从不"做"执行。
- **分配(给每个子多少)** 才是唯一可能加 agent 负担处,且**只在做成"显式报数字"时才有负担**。规避:
  - **不让 agent 报基数**——LLM 是基数白痴、序数高手,且分配判断**本就潜伏在"分解"动作里**(决定 spawn 谁做什么,已隐含谁大谁小)。
  - **分层**:① role 默认档(系统按 role 发预算,常见路径 **agent 零负担**)→ ② 可选序数微调(agent 说"这个是难点",系统翻译成数字)→ ③ 系统**钳制 + 守恒 + 自留**(超发自动钳到"剩余减地板",agent 永不碰算术)。
  - **先上 role 默认档**:终止检测对分配质量**鲁棒**(守恒与分配聪不聪明无关),所以可先发笨版,测到浪费再加序数微调,**永不上"agent 报数字"档**。
- 原则:**agent 的认知本身是稀缺额度**。研究靶子是涌现委派结构,不是涌现预算术——别把 agent 注意力花在 credit 算术(管道)上,留给"谁该被委派、做什么 role"(结构)。

### 2.3 fork-join = 退化特例

spawn 自动附加"等子 palimpsest 全部终止"条件;**父的延续不是挂起的进程,而是一个新 scriptio**——从背衬存储重建 repo 状态 + 注入子结果。父前后两个 scriptio、同一 palimpsest。现有 join rehydration(`run_round.py`)即此。

### 2.4 判官 = 外部 done 权威

LLM 不可靠自终止(AutoGPT 式无限繁殖即反例),故 done/收敛由**客观 scorer 门控**。真实-LLM 阶段宜用 **quorum + judge-survivors**(凑够 k 个终止→判官在幸存者里挑→杀其余),而非脆弱的 join-all(一个 hung/崩的子拖死整个 join)。

### 2.5 单一通用 role(最简形态)

本单元只有**一个通用 role**,**不分 planner/actor**(后者是旧 factorio evo 遗留;预先拍死"谁分解、谁执行"会抹掉本该涌现的分工)。role 定义不变,行为由 **scriptio 的装配上下文**特化:

- 装配「任务块 + credit」→ 干活,撞到装不下就 spawn 分裂(work / split)。
- 重建为父(可重入,§2.3)装配「子结果」→ 整合或续传(join / continuation)。
- (实验 treatment)装配「grievance + 留出结果」→ 提议改 evo(meta 层,见 v1 文档 §7)。

> 三种"角色"是同一 role 的不同装配,不是三个 role——差异在 context fn 装配什么,不在 role 分类。§2.2 的"role 默认档"随之退化成单一默认预算,分配靠父的序数微调。**imposed 的是层与仪器,emergent 的是层内的角色分化(谁专做什么由约定漂出,不由系统预定义)。**

**塌不掉、且本就不是 role 的只有系统基建**:done 权威 / scorer(§2.4,客观门控,防不终止)。它是基建,不是会被涌现出来的角色。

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
