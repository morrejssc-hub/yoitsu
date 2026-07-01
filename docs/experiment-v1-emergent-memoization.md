# 实验 v1:超线性强制下的涌现记忆化与寻址约定

> **[Gen-2 TARGET 设计 — 非当前代码的描述]**
> 本文件是 **Gen-2 目标实验设计**,不是对当前实现状态的描述。当前代码处于迁移中途:palimpsest 单元(scriptio + job-control I/O)已迁移并可运行;但 trenni(编排器)尚未迁移,credit 守恒 / weighted-reference-count 终止 / 可重入父 / 共享 spawn-tree KV root / v1 任务 harness 均**尚未实现**。提交信息中出现"符合新 palimpsest 定义"或"全绿(分包)"等字样,**不等于**相应架构已实现或对齐。

> 2026-06-30 设计对话定稿。本文是「自主委派涌现结构」的**第一版具体实验**。
> 概念底座见 `palimpsest-architecture.md`(名词、credit、spawn/done、存储、workspace);本文是它的一次 instantiation。
> **取代** `dag-convergence-experiment-design.md`(那版把靶子设成"spawn-DAG 收敛到固定 DAG",且混入大量已过时的 yoitsu-v2 基建坑;本版把靶子换成可被超线性成本**强制**、且有 ground truth 可测的涌现)。
> **修订 `palimpsest-architecture.md` §0**:那里说"涌现只活在 spawn 拓扑、不引入 blackboard"。本版细化为**两张正交的图**(见 §5):硬图(spawn-DAG)刻意保持简单,软图(黑板读写图)刻意自由,**主测的涌现活在软图上**。这不违反 §0——§0 拒的是 blackboard 的"认领/防伪/身份"机器(解我们没有的问题),本版用黑板只做**跨节点复用**(stigmergic 内容存储),不做认领。

---

## 0. 一句话的赌注

给**最小机制** + 一个**超线性单节点成本**的任务 + 紧到"不共享就算不完"的 **credit**,赌一群 palimpsest 会不会在黑板上自己长出 **memoization**(算前查板、算后贴板),并进一步长出一套让互不相识的兄弟节点**互相找到对方结果的寻址约定**。

**那套寻址约定,就是我们要观察的那个具体涌现。** 它能不能涌现、能不能跨轮结晶,就是这个实验的因变量。

---

## 1. 方法论:条件是仪器,不是彩票

前几轮把"涌现"拆出一摞必要条件(数据依赖分解、紧 credit、复发感知、内化成本、摊销窗口、介质 affordance + 绑定)。这摞条件**苛刻且不确定**,顺着看会觉得"自然观察到涌现几乎不可能"。

这个忧虑错在"自然"。**没有任何强涌现是在裸系统里自然被观察到的**——Bénard 对流胞不会在随便一摊水里冒出来,你 held 住温度梯度和几何,然后卷自己出现。受控条件是唯一能干净看见涌现的地方。

所以那摞条件**不是每张都得中奖的彩票,是仪器的旋钮**——每一条都是你**拧**的受控变量,不是你**掷**的骰子:

| 条件 | 怎么 clamp |
|---|---|
| 紧 credit | **设**参数 |
| 数据依赖分解 | **选**任务(踢掉素数计数那种 embarrassingly parallel) |
| 复发感知 | **建**跨轮记忆(treatment 臂) |
| 介质 affordance + 绑定 | 照这个**造**黑板 + evo 提拔通道 |
| 内化成本 | 把 credit **接成**沿子树计费、父问责 |

clamp 完所有**可工程的**条件后,**只剩一个拧不动的旋钮**:LLM 拿到全部 affordance 和压力后,**有没有那个认知能力,意识到"我该去板上看一眼、按大家认的方式命名",而不是在 prompt 空间里更使劲地磨**。

**这一个未知就是全部研究问题,其余全是把它孤立出来的脚手架。** 仪器的回报是把一个没用的 null("没观察到,可能没走运")变成一个有信息的 null("条件全拉满,当前 LLM 仍不产生 stigmergic 记忆化"→ 把能力缺口精确定位到"识别子问题等价 + 约定地址"这一步)。

---

## 2. 给什么(apparatus,只给 mechanism)

- `spawn`(造子,对**为什么**不持立场)——已有。
- **可重入的父**(本版唯一的原语缺口,见 §2.1、§11.4):父被子的**结果/终态事件**唤醒(level-triggered + 合并)、被 context fn 重建、自己评估谓词、决定 act/sleep/cancel。
- **黑板**:共享可变存储,**无 schema、无协议**。属 evo 层 / 软的(§5)。
- **credit**(守恒、沿子树计费、父问责),**设得很紧**(§3)。
- **一个统一 role**:干活,撞到装不下就 `spawn` 分裂(递归那一种,是唯一结构生成性的协作模式)。
- **bilevel**:meta 层(**同一 role**装配 grievance + 留出结果)+ 跨轮记忆(**仅 treatment 臂开**,§7)。

**不给**(关键纪律):memo 缓存功能、`wait_for=quorum(k)`、黑板 naming schema、`inherit_context`、pipeline/worklist 调度。共享、寻址、投票、续传——**全部必须 agent 自己用上面的 mechanism 搭出来**。

### 2.1 mechanism-not-policy:为什么不直接加这些 affordance

**表达力和涌现在这里反相关。** 每往原语里加一个 affordance(quorum 谓词、inherit_context、race 语义入参),就是**实验者替 agent 预先回答了一个协调问题**。`wait_for=quorum(k)` 把共识语义焊进了原语;`inherit_context` 预判了"续传是饱和的合法回应"。这些一旦做成参数,观察到的"协调"就是你 author 的,不是涌现的。

> **原则:原语只能是 mechanism(无内建协调语义的能力),绝不能是 policy(语义被焊进的协调模式)。所有协调 policy 必须由 agent 用 mechanism 搭出来。**
> `spawn`=mechanism;黑板=mechanism;`wait_for=quorum(k)`=policy(拒);`inherit_context`=伪装成 mechanism 的 policy(拒)。

**唯一的原语补丁是"可重入的父"**,而它恰好是 mechanism:它不是更富的 `wait_for` 取值,而是"父能被子事件反复唤醒、每次自己决定"。这一个机制同时收掉 async、quorum、continuation 三样,**一样语义都不焊进原语**——quorum 是"父被唤醒时数票"、continuation 是"父被唤醒时接力",都活在父的 join-role 推理里。它也不违反 §架构 的 no-scheduling(没有容量管理 / dispatch,只是把"按条件重建父"的触发器从"全完成"放宽到"子的结果/终态事件,自评谓词数票/接力"——见 §11.4:KV 不发事件后订阅塌成单一事件类)。

---

## 3. 经济学:拆分凭什么省 —— 单节点成本必须超线性

直觉上拆分**增加**成本(协调常数)。它凭什么反而省?设单节点解规模 n 的成本是 C(n),拆成 k 份每份 ~n/k:

$$ k\cdot C(n/k) + O(k)\ \overset{?}{<}\ C(n) $$

- **C 线性**(C(n)=an):k·C(n/k)=a·n=C(n)。算力零节省,白付协调常数 → **严格更差**。**一个复杂表达式求值就是这种**(每算子碰一次,线性)——所以表达式当任务不行。
- **C 超线性**(如 a·n²):k·C(n/k)=a·n²/k,**拆 k 份直接把主导项除以 k**;n 够大净赚。

协调常数 `O(k)` 不是 bug:它定义一个**临界规模 n\***,n>n* 拆才赚、n≤n* 直接做。"撞到 n* 才分裂"这个阈值判断,本身就是要观察的涌现之一。

**LLM 的超线性两个干净来源:**
1. **上下文退化(effect 层面超线性)**——多塞一倍 doc 不是多花一倍,而是 quality 塌、retry 爆("lost in the middle")。**这正是"隔离上下文降输入消耗"——LLM 基底自带的超线性,不用人工制造。**
2. **朴素搜索 / 冗余指数**——重叠子问题不共享=指数重算,记忆化=多项式。

**还要窄接口(small separator):** 拆开后跨节点交换的东西必须小,否则没隔离掉任何上下文。稠密耦合的问题拆了也不省。

### 任务设计判据(五条)

> **超线性单节点成本** + **窄接口(可分离结构)** + **平凡叶子**(失败=协调非能力,隔离出唯一未知) + **植入 ground truth**(干净 scorer) + **可调耦合**(拓扑负载旋钮)。

表达式 fail 在第一条(线性);稠密约束问题 fail 在第二条(无窄接口)。甜区=**超线性 + 稀疏耦合**。

---

## 4. v1 任务

### 4.1 主任务:植入式"调查 / 取证"合成(最贴"隔离上下文"机制)

构造 ~200 篇短生成文档(证词 / 日志 / 记录),一个问题,其答案是一条**事实链**:"A 在 T 时刻在 P,因为 doc-37 说 X、doc-152 说 Y,二者结合"。植入时整条链已知 → **ground truth 干净可判**。

| 判据 | 在本任务里 |
|---|---|
| 超线性成本 | 单节点塞不下 200 篇且 quality 塌;事实间 all-pairs 连接 O(n²) |
| 窄接口 | 抽出的原子事实很小,跨节点只传事实不传原文 |
| 平凡叶子 | 读几篇、抽事实 —— LLM 最擅长,capability 噪声最低 |
| 植入 GT | 答案是植入事实的已知函数,可机判 |
| 可调耦合 | 问题有多 cross-cutting = 一个事实被多少条链复用,可拧 |

**为什么主推它:** 超线性是 LLM 基底**自带**的(不用论证),叶子是 LLM **最强**的(噪声最低),且生态有效(就是 deep-research / RAG agent 在做的事,结论可迁移)。

### 4.2 配套任务(消融):合成 lemma-chaining / 可达性

一套简单 rewrite 规则或隐式图,目标需链很多步简单局部推导。朴素探索超线性(指数 / 反复重扫),中间 lemma / visited-state 被复用 → 板=共享 lemma 表。叶子=应用一条规则(平凡),全局=超线性搜索,GT=推导可验,重叠度可拧。

**它和主任务产出同一个涌现**(共享存储 + 寻址约定 + 分裂阈值),**只是超线性来自组合爆炸而非上下文退化**——两个来源各跑一臂,交叉验证"涌现是否依赖超线性的具体形态"。

### 4.3 credit 设定

把 credit 设到:**朴素(不共享 / 不分解)超预算算不完,共享 + 分解才能完成**。于是共享不是"更好",是**唯一能完成的路**。最好做**梯度版**(共享得越多走得越远),给一个连续的 sharing-efficiency 因变量,而不是 solve/fail 悬崖。

---

## 5. 两张正交的图:硬图保持简单,软图承载涌现

| | 硬图:spawn-DAG | 软图:黑板读写图 |
|---|---|---|
| 是什么 | **谁被创造**(父 spawn 子的边) | **谁和谁说话**(读 / 写同一黑板键) |
| 纪律 | 刻意简单:fork-join 族(可重入父 = async/quorum/continuation 的 mechanism 底座) | 刻意自由:任意图 |
| 调度 | 不背调度(no-scheduling 不变量) | stigmergic:异步、有损、无握手,**不需要调度器** |
| 在本实验 | 记录分解结构(§6 ①) | **主测的涌现在这里**(§6 ②③) |

**关键:软图不逃离同步阻塞,它只承载黑板能 stigmergic 承载的协调**(异步、有损、无握手:读当前状态→行动→写)。它**承载不了** streaming / pipeline(有序、完整、有握手)——那要求事先商定协议 = 强加协调 = 涌现的反面,**正确地落在范围之外**,不是"交给黑板"。

> 两棵在硬图上无边相连的独立 fork-join 子树,完全可以在软图上通过读写同一些键稠密协作。**spawn-DAG 扁平不再等于"没涌现",而是"涌现转移到了软图,去那张图看"。**

**软图的底座 = 内容寻址存储,不是黑板。** 拒 blackboard 拒的是它的认领 / 防伪 / 身份机器(解我们没有的问题);共享消息的**本质**底层已有——软图就是 **eventstore 的读写 / 查询图**,不另造黑板。但 memoization 要省,查必须 **O(1) 键查**:"扫日志"是 O(n),会把想省掉的超线性重新引回来。所以软图骑在**内容寻址存储**(架构 §3 的 blob 面,按子问题规范形做键)上,而 §6 ③ 的**寻址约定 = 涌现出来的键方案**——它 load-bearing 是**经济学强制**(键不一致 → 兄弟找不到 → memoization 一分不省),不是锦上添花。

---

## 6. 预测的涌现(按惊讶度 / 有无先例排)

**① 分解树贴合调用图**(最不惊讶,强先例)。spawn-DAG 收敛到问题的递归结构;事前未知、事后可验。住在硬图。

**② 黑板记忆化**(中等,先例扎实)。节点 spawn 重算前先查板、算完回贴。读写图与最优共享 DAG 重叠。先例:蚂蚁信息素(查板=循迹)、Hearsay-II 黑板系统、GP 的 ADF 模块化。住在软图。

**③ 共享寻址约定**(真正的奖品,LLM 上没干净见过)。这是 ② 的**隐藏前提**:要复用兄弟的结果,必须用**和它一样的方式命名**子问题(`personA@placeP@timeT` / 子问题规范形),它才找得到。这个地址方案我们**没给**,必须被约定出来——这就是 norm 涌现落地成可测的东西,且直接检验它的两个前提(**绑定**=evo 提拔、**复发感知**=跨轮记忆)。

**④ 行为分化**(最思辨,无 LLM 先例,"想象不出内容"的那种)。只有一个通用 role(架构 §2.5),在 evo 压力下,**同一 role 会不会发展出专化行为**——有的 scriptio 主要往内容寻址存储贴(索引者)、有的主要查(消费者)、有的交叉核对(校验者)?这不是系统 spawn 预定义的角色类型,而是**同一 role 的行为在约定里漂出分工**。**能预测"会分化",预测不出"分化成什么"——那个想象不出来,正是"系统找到你没法 author 的结构"。**

> 副产品:LLM 原子步偶尔算错 → "贴板前交叉核对"可能作为**校验 norm** 涌现。引入 capability 噪声,当副产品看,别当主线。

---

## 7. control vs treatment

| | control(实验 A) | treatment(实验 B) |
|---|---|---|
| 跨轮记忆 / evo-optimizer | **关** | **开** |
| 每轮的寻址约定 | 各轮可能各发明、互不兼容 → 复用失败 | evo 把发现的约定**提拔进 seed role** → 跨轮结晶 |
| schema 熵 | 居高不下 | **收敛** |

**两臂之差 = schema 熵是否收敛**,这把"独立 N 轮 = control / 反馈 = treatment,有没有收敛意识"做成了一条可画出来的曲线。

**bilevel = 一个 role,两个层(不是两个角色种群):**

- **对象层 scriptio** 装配「任务块 + credit」,单一目标=完成任务;对 evo 只读,只持**弱提议权 = 申诉 / 症状权**(报"我重算了""这 prompt 有歧义"),**不是补丁提交权**(写 evo diff 会让 role 懂架构、分心)。
- **meta 层 scriptio** 是**同一个通用 role**(架构 §2.5),被装配「grievance + 留出结果」,目标=改进 evo、按留出成功率打分;做症状→evo diff 的诊断处方。
- **objective-separation 用装配上下文实现,不用角色分类**:没有任何一个 scriptio 同时背两个目标 → 不重新引入 Goodhart。**"meta 层"是仪器**(开 / 关 = treatment / control),不是一个角色。
- 产物经 **validation 闸**(只在 optimizer 没见过的留出任务上也提升 sharing-efficiency 才 ship)落库。同一 role 意味着改 evo 也改 optimizer 自己(self-improving),validation 闸把它锚在对象层表现上,防自肥漂移。

---

## 8. 度量、判赢、informative 的 null

- **主因变量:** 涌现读写图 ∩ 最优记忆化 DAG 的重叠率(软图负载探针 = 读写图密度 + 重写率)。
- **判 treatment 起效:** schema 熵跨轮收敛 + sharing-efficiency 单调升 + evo 里出现一条被提拔的"查板 / 命名"规则。
- **顺带验 bilevel:** optimizer 能否把"我重算了"的反复 grievance 归因、提拔成 role 修订(**meta credit-assignment 在这里可验**,因为最优共享给了干净的归因信号 —— 见 §10 这是最难的部分)。
- **informative 的 null:** 全 clamp 后 agent 仍各算各的、烧光 credit、从不查板,或查了但命名不兼容、复用失败 → "即便梯度拉满,当前 LLM 不自发产生 stigmergic 记忆化" → 把能力缺口精确定位在"识别子问题等价 + 约定地址"。**这是强否定,不是没走运。**

---

## 9. 先例 / 谱系

- **stigmergic 复用 / 记忆化**(机制有深厚先例,但 LLM regime 空白):蚂蚁信息素最短路、Hearsay-II 黑板系统(1970s–80s)、Koza GP 的 ADF 模块化(复用结构在成本梯度下被演化出来)。
- **本实验的位置:** precedented mechanism, unclaimed regime —— 没人干净地让一群 LLM agent 自己长出记忆化 + 寻址约定。这是理想的赌:机制被反复验证过,只剩"LLM 有没有能力利用这个梯度"一个未知。
- 拓扑 / 收敛 baseline:MacNet / DyLAN(精确引文待核)。

---

## 10. 开放 / 暂缓

- **最难的承重点:meta credit-assignment** —— round N 由 role R 提的议,被采纳后 N+1..N+k 的 sharing-efficiency 变化如何归因回它(延迟 + 混淆)。归因做不出 → optimizer 退化成 accept-all(噪声)或 evo 空间随机搜。**整套能否转起来押在这里。** 本任务因有最优共享的 ground truth,归因信号比一般任务干净,是先攻它的理由。
- **validation 闸的留出集**怎么取(同分布、optimizer 没见过、且闸自身不被 Goodhart),待定。
- **可重入父 + credit 已收敛**:重建触发见 §11.4;credit 拆 **handle(守恒 WRC,程序性全还,记 palimpsest 账,均分)+ amount(可烧,资源门控,分配按 §2.2)** 双 facet、重入对账见架构 §2.1 / §2.3。**残留仅标定**(初始 W、叶子 amount 地板、每次重入的 amount 成本)= 实现期调,非设计期。
- **claim-only 已拍板**(§11.6,含 scalar-overwrite / 不透明 value 两个子决定 + falsification 挂钩)。
- **WIP 闭环**(架构文档 §8)仍暂缓,与本实验解耦。

---

## 11. 衬底决策(2026-07-01 设计对话收敛)

本节把 A2(可重入父 + 共享 KV)相关的一串衬底决策钉进仪器清单。**它们大多是"防止实现时反弹"的红线**——留在对话里,下次实现极易把 write-through 留着、或把交替 serialize 掉、或让 DAG 去 observation 里捋。锚定 `palimpsest-architecture.md`:名词/credit/存储,以及 **§2.6 终态两轴**(程序性 vs 语义,吸收自旧 ADR-0020/0019)。

### 11.1 KV 共享范围 = per-spawn-tree,不是 per-job,也不是全局

KV(架构 §3 内容存储的 key-addressed 面)是软图(§5)的衬底。**"谁跟谁共享一个命名空间"本身是实验变量**,不能随手设成全局:寻址约定(§6③,主因变量)只在共享命名空间里才有意义。

- **正确 scope = 每棵 spawn 树一个 root**,root 在根节点 spawn 时生成、被所有子孙继承 → 兄弟能跨节点互查 memo,但**跨轮隔离**(多轮叠加算 consensus-DAG 时每轮是干净独立样本)。
- **不是** per-job(当前 `KvCapability` 默认:root 落到带 `<job_id>` 的路径 = 隔离,只是"没人注入共享根"的 fallback,机制层已留缝:`ctx.resources['kv_root']` 优先级第 1)。
- **不是**全局跨轮(那是"跨轮累积学习"另一个实验,会污染 consensus-DAG 测量)。
- 注入通路(**上游待 A2 建**):**唯一真身是下游缝**——`KvCapability.setup` 里 `ctx.resources['kv_root']` 优先级第 1(`capability.py:415`)。**上游不存在**:`SpawnedJob` 无 `kv_root` 字段、`YOITSU_KV_ROOT` 全 `packages/` 零命中、env→`ctx.resources` 的消费端也没写。可复用的**既有插入点**:`local_orchestrator._handle_spawn`/`_launch_job` + `RuntimeSpecBuilder.build(extra_env=...)` 这条通用 env 通道(`runtime_builder.py:78`)。A2 要连的整条=加 `SpawnedJob.kv_root`(同 spawn-tree 同值)→ 经 `extra_env` 设 `YOITSU_KV_ROOT` → runner 读进 `ctx.resources['kv_root']`。

与 artifact 的区别是**故意**的:artifact 是内容寻址(hash,全局唯一安全,同 hash 必同内容);KV 是 key 寻址 + overwrite + key 由 agent 任意选,全局共享会互相覆盖。

### 11.2 KV 三层 + buffer-and-flush 回合原子

写路径分两层,**对 agent 透明**:

| 动作 | 落在哪 |
|---|---|
| `kv_put` / `kv_get`(**tool**) | **只碰工作区本地缓存** |
| setup(cap) | 从共享 root **快照** seed 本地缓存 |
| finalize(**fn**) | 把本地新条目 **merge flush 到共享 root**(逐 key,last-flush-wins) |

- scriptio 视角:put 后 get 走本地缓存,**根本不必知道落在哪**。读 = 启动快照 ∪ 自己的写。
- **结构性强制回合原子**:tool **够不到**共享盘,只有 finalize 能写、且只在成功时写 → 崩在 finalize 前,写全丢,共享板不被半截 memo 污染。这对多轮 consensus-DAG 干净度是实打实的收益;副作用叠加压力(长 scriptio 没法中途 checkpoint → 被推向更短回合 → 更细分解)。
- **必改**:当前 `KvCapability` 是 **write-through**(`palimpsest/runtime/capability.py`,put 立即落盘)→ 要改成 buffer-in-workspace + finalize flush。
- **承重 ordering 不变量**:KV flush(finalize)**必须 happen-before `agent.job.completed` 发射**。否则父在 completed 上醒来 → 读共享板 → flush 未发生 → 读到旧板、误判子无产出。这是"completed 事件落 JSONL 后父才重建"那条既有不变量(record-then-act,`local_orchestrator._rehydrate_join`)的 KV 版。`KvCapability.finalize` 做 flush 且**不得吞异常**(flush 失败 = 回合失败,不能静默丢结果还报 completed)。

### 11.3 KV 不发事件;跨 scriptio 只有"结果"经边界可见

KV 写**不进 lineage 面**(不发 `kv.put` 之类)。跨 scriptio 唯一可见的是一个 scriptio 的**结果**,且只在其终结那一刻可见(经 11.2 的 flush)。

后果:**没有 mid-run 的活 KV 通信**。两个 agent 想"运行中经 KV 通信",只能靠**父交替启动 scriptio**实现(A 跑完 flush → 父在 A 的 completed 上醒来 → 启 B,B 的 setup 快照已含 A 的写)。这是有意抬高压力——堵死"单进程内 busy-wait 长轮询"这条逃生路(那条路把协调塌进一个长生命进程的 async 等待,正是要避免的工业界直接委派样子)。

### 11.4 可重入父塌成最小形状(订阅"结果",非富订阅集)

11.3 一旦定了 KV 不发事件,值得醒来的协调事件**只剩一类**:子的结果/终态。于是"订阅一个事件**集合**"失去动机(集合退化成单元素),可重入父塌成:

> **子的结果/终态 lineage 事件唤醒父(level-triggered + 合并)→ 父自评谓词决定 继续 / 让出 → credit 兜底终止。**

- `AllCondition` 作为**调度原语可删**;join-all / quorum-k / async / continuation 全是这一个机制下**自评谓词的特例**,一样语义不焊进原语(兑现 §2.1)。
- **结果/终态事件双用**:既是协调触发,又是 **DAG 重建的节点/边**。它必须留作**一等 lineage 事件**——否则还原 DAG 要去 observation 洪流里捋(架构 §2.6:event store 是终态的因果权威)。**DAG 只骑程序性 lineage 终态,永不碰 observation。**
- 留着的机械件:**合并(coalescing)**(重建父 = 起子进程,一阵 completion 别爆一阵 spawn);"哪些子唤醒我"是 task-id scope、隐含在父的 spawn 结构里,不另造机制。
- **交替必须被 agent 发现,系统不得 serialize**(红线)。底座只提供 边界可见 KV + 可重入父两个 mechanism;父**选择**串行读写是要测的涌现 policy,写 serializer = 把答案烤进底座。

### 11.5 程序性 vs 语义两轴(架构 §2.6),credit 只骑程序性

架构 §2.6 把终态拆成两轴(旧 ADR-0020 的多层在本地架构——无 podman supervisor——塌成两轴):

| 轴 | 是什么 | 谁权威 | 驱动什么 |
|---|---|---|---|
| **程序性** | finalize 成功 + 子进程干净退出 + orchestrator harvest/flush 确认 | 系统(event 记录) | **job 终态 + DAG 真值 + credit 终止** |
| **语义** | agent 声称完成 / 自爆无法完成 | 外部 done 权威(判官 / scorer,§2.4;**summary 非终态证据**) | 父读语义轴决定 重 spawn / 接受 / 上抛 |

> **权威的 scope 分两层**(避免"父自评"与 §2.4"done 由外部 scorer 门控、不押 LLM 自终止"读起来打架):**顶层收敛**由 scorer/判官门控(根节点 done);**非根父**读语义轴自决 respawn/接受/上抛,但**其结果最终仍受顶层 scorer 门控**——父不是 done 权威,只是语义轴的消费者/驱动者。

**付款点:credit 只骑程序性轴。** 句柄归还发生在**程序性终止**,与语义成败无关。于是 "LLM 自爆" = 程序性成功 + 语义失败 → 句柄正常归还、credit 正常回流、**不泄漏**、**终止对语义质量鲁棒**(兑现"终止对分配质量鲁棒"+"enforcement 永远系统硬来")。两轴解耦,credit 守恒 与 协调决策 互不纠缠。

### 11.6 board 装"声称的结果"非"验证的结果"(claim-only,已拍板)

11.2 的 flush 门在**程序性**成功 → 一个程序性完成、语义却错/自爆的回合的 KV 写**会照样上板**。兄弟 mid-run **拿不到 GT、无法验证**这条 memo。于是"**要不要信这条 memo**"落进软图,成为**可能涌现**的约定的一部分——memoization = 查板 **+(可能)评估可信度**。

**拍板 claim-only**,三条收敛理由(第一条决定性):

1. **mechanism-not-policy(决定性):** verified-only = 系统替 agent 做交叉核对 = 把 §6 那条"**可能**涌现的校验 norm"预先焊进底座,和 `wait_for=quorum(k)` 同类政策泄漏。
2. **trivial-leaf clamp 使之安全:** §4 刻意选平凡叶子 → 错 memo 天然稀少;v1 测**命名/复用**,不测信任。
3. **干净模型:** verified-only 要把 flush 挪到父/judge 判后,打破 §11.2"子 finalize 即 flush"、把落盘拖到跨节点。

连带两个子决定:

- **(a) KV 保持 scalar-overwrite(一键一值、后写覆盖),不做 multi-value。** multi-value 会**额外**要求涌现一套"reconcile 冲突 claim"的第二层约定,过载主变量(应**只隔离命名约定**)。代价认领:**错 memo 静默覆盖对 memo**——trivial-leaf clamp 下可接受;memo 投票(trust-via-agreement)= v2。
- **(b) KV value 保持不透明字节,系统不加 provenance envelope。** agent 想给 memo 判信任,自己往 value 里写 provenance;系统 KV 越纯(`key→bytes`)越是 mechanism。provenance 若涌现,是 agent 在 value 里约定出来的,不是系统给的。

> **falsification 挂钩:** 若 v1 的 null 长成"board 被错答污染跑不动"而**非**"没长出命名约定",说明 trivial-leaf clamp 没夹紧(叶子没那么平凡)→ 回调任务(让叶子更平凡),**不是**回来加 verified-only。

### 11.7 回合固定成本必须钳得远小于超线性收益

每个回合 = 一次子进程 spawn = 固定开销。若它相对超线性收益太贵,agent 永不选交替、只并发冗余算 → 分不清"LLM 想不到 memoization"和"memoization 在此成本比下本就不划算"。**回合成本项进 §1 的 clamp 清单**(否则 null 不可解读:仪器 vs 能力)。
