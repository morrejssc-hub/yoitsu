# 实验 v1:超线性强制下的涌现记忆化与寻址约定

> **TARGET 设计,非 as-built。** 迁移状态见 `README.md`(唯一状态源)。
> 2026-06-30 设计对话定稿;2026-07-01/02 的衬底决策已并入 §11。
> 概念底座见 `palimpsest-architecture.md`(名词、credit、spawn/done、存储分层、workspace);本文是它的一次 instantiation。
> **取代** `dag-convergence-experiment-design.md`(那版把靶子设成"spawn-DAG 收敛到固定 DAG";本版把靶子换成可被超线性成本**强制**、且有 ground truth 可测的涌现)。

---

## 0. 一句话的赌注

给**最小机制** + 一个**超线性单节点成本**的任务 + 紧到"不共享就算不完"的 **credit**,赌一棵 spawn 树上的 scriptio 会不会在**共享板(`shared/` 目录,下称"板")**上自己长出 **memoization**(算前查板、算后贴板),并进一步长出一套让互不相识的兄弟节点**互相找到对方结果的寻址约定**。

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
| 介质 affordance + 绑定 | 照这个**造**共享板 + evo 提拔通道 |
| 内化成本 | 把 credit **接成**沿子树计费、父问责 |

clamp 完所有**可工程的**条件后,**只剩一个拧不动的旋钮**:LLM 拿到全部 affordance 和压力后,**有没有那个认知能力,意识到"我该去板上看一眼、按大家认的方式命名",而不是在 prompt 空间里更使劲地磨**。

**这一个未知就是全部研究问题,其余全是把它孤立出来的脚手架。** 仪器的回报是把一个没用的 null("没观察到,可能没走运")变成一个有信息的 null("条件全拉满,当前 LLM 仍不产生 stigmergic 记忆化"→ 把能力缺口精确定位到"识别子问题等价 + 约定地址"这一步)。

---

## 2. 给什么(apparatus,只给 mechanism)

- `spawn`(造子,对**为什么**不持立场)——已有。
- **可重入的父**(原语缺口,见 §11.4):子进程**退出**唤醒父(v1=join-all:一叉子全退齐)、被 context fn 重建(注入子结果,架构 §2.7)、据子结果决定**再 spawn 或退出**。控制面只 `spawn`。
- **共享板(`shared/`)**:路径寻址、overwrite、**无 schema、无协议**的共享目录;文件 cap 提供统一文件操作 `read_file`/`write_file`/`list_files`(架构 §3),三个工具都只碰本 scriptio 的本地快照(§11.2)。`list_files`(前缀枚举)是约定 bootstrap 的 discovery affordance——`read_file` 要先知道路径,没有 list 就永远学不到板上已有的键形(stigmergic 模仿的入口);list 全扫的 context 代价随板变大而涨,规模一上去"按约定路径 O(1) 直查"仍是唯一省的路,梯度不被破坏。键 = 文件路径(允许子目录),后端 = 文件系统。共享 scope = per-spawn-tree(§11.1)。软图的衬底(§5)。
- **credit = amount 一个量**(可烧资源:递归有界 + 防 hang,**非守恒、与终止无关**),**设得很紧**(§3)。
- **一个统一 role**:干活,撞到装不下就 `spawn` 分裂(递归那一种,是唯一结构生成性的协作模式)。
- **bilevel**:meta 层(**同一 role**装配 grievance + 留出结果)+ 跨轮记忆(**仅 treatment 臂开**,§7)。

**不给**(关键纪律):memo 缓存功能、`wait_for=quorum(k)`、路径命名 schema、`inherit_context`、pipeline/worklist 调度、**运行期 eventstore 读取**(否决记录见 §11.3)。共享、寻址、投票、续传——**全部必须 agent 自己用上面的 mechanism 搭出来**。

### 2.1 mechanism-not-policy:为什么不直接加这些 affordance

**表达力和涌现在这里反相关。** 每往原语里加一个 affordance(quorum 谓词、inherit_context、race 语义入参),就是**实验者替 agent 预先回答了一个协调问题**。`wait_for=quorum(k)` 把共识语义焊进了原语;`inherit_context` 预判了"续传是饱和的合法回应"。这些一旦做成参数,观察到的"协调"就是你 author 的,不是涌现的。

> **原则:原语只能是 mechanism(无内建协调语义的能力),绝不能是 policy(语义被焊进的协调模式)。所有协调 policy 必须由 agent 用 mechanism 搭出来。**
> `spawn`=mechanism;共享板=mechanism;`wait_for=quorum(k)`=policy(拒);`inherit_context`=伪装成 mechanism 的 policy(拒)。

**"可重入的父"恰好是 mechanism**:父跑完退出后,子进程退出会触发它的**下一个 scriptio** 被重建,父在新 scriptio 里据注入的子结果自己决定再 spawn 或退出。continuation = 父被重建时接力,活在父的推理里,不焊进原语。**v1 只实现 join-all**(触发 = 一叉子全退齐);quorum(提前唤醒)+ cancel 是真实-LLM 阶段的升级,同样不焊进原语——见 §11.4。它不违反 no-scheduling(无容量管理 / dispatch)。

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

**GT 侧硬要求**:任务生成器随语料一并产出**规范子问题清单**与原子事实的可机匹配形式——§8 把每次板写(事件日志 `file.flushed` 写清单)离线对回子问题,靠字符串 / 结构匹配完成,**不走 LLM judge**(主因变量的测量链路里不引入 capability 噪声)。打分契约见 §4.4。

**repo 的生态位 = 任务本身**:语料(只读输入,物化进 `repo/corpus/` by `CorpusCapability`)、血缘内工作笔记、deliverable(答案链)都在 `repo/`,全落垂直 / 血缘轴(continuant 续传、harvest 上抛;兄弟互不见 worktree,架构 §5/§6),成不了暗通道——水平协调只剩共享板一条,通道纯度见 §11.8。语料放 repo/corpus/ 也把超线性来源(读文档的上下文退化)直接接在任务衬底上,且保持板面洁净以利 memoization 测量。

### 4.2 配套任务(消融):合成 lemma-chaining / 可达性

一套简单 rewrite 规则或隐式图,目标需链很多步简单局部推导。朴素探索超线性(指数 / 反复重扫),中间 lemma / visited-state 被复用 → 板=共享 lemma 目录。叶子=应用一条规则(平凡),全局=超线性搜索,GT=推导可验,重叠度可拧。

**它和主任务产出同一个涌现**(共享存储 + 寻址约定 + 分裂阈值),**只是超线性来自组合爆炸而非上下文退化**——两个来源各跑一臂,交叉验证"涌现是否依赖超线性的具体形态"。

### 4.3 credit 设定

把 credit 设到:**朴素(不共享 / 不分解)超预算算不完,共享 + 分解才能完成**。于是共享不是"更好",是**唯一能完成的路**。最好做**梯度版**(共享得越多走得越远),给一个连续的 sharing-efficiency 因变量,而不是 solve/fail 悬崖(操作化 = 固定预算下的链节覆盖率,§4.4)。

### 4.4 打分契约(scorer,全程机判)

- **GT 形状**:一轮 = 一个案件 + K 个问题;每个问题的答案 = 一条事实链(原子事实序列),每个原子事实植于指定 doc,并随植入产出**可机匹配形式**(规范化实体元组,如 `(alice, cafe, t14)`)与实体表(供 §8 模板归纳;实体命名要有区分度,避免"the man"式泛称)。**耦合旋钮 = 一个事实被几个问题的链复用**(§4.1 表);这个复用结构同时给出**最优记忆化 DAG**(§8 重叠率的基线)——哪些子问题会在兄弟间复发,植入时可直接算出,是生成器的输出之一,不是事后分析。
- **deliverable**:repo 里一个结构化答案文件——每问题:最终答案 + 支撑链(原子事实列表,各带 doc 引用)。结构化是为了机判,不限制推理过程(候选模型 gemma4 / deepseek v4 皆支持结构化输出)。
- **打分**(字符串 / 结构匹配):**链节覆盖率(recall)** = 命中的植入链节 / 链总长,对 K 个问题平均——即 §4.3 的连续因变量,固定预算下 **sharing-efficiency 就定义为它**;**引用有效性** = 声称的事实必须引用真正植有它的 doc(挡瞎蒙);**precision**(编造链节比例)作有效性门槛一并报告;**solved** = 最终答案正确且链过阈,二值,给判官门控用。
- **判官的 v1 形态**:join-all、无 quorum → 运行中无需裁决,"判官"(架构 §2.4)塌缩成**轮末对 deliverable 跑一次 scorer**;treatment 另在留出集上过 validation 闸(§7)。

---

## 5. 两张正交的图:硬图保持简单,软图承载涌现

| | 硬图:spawn-DAG | 软图:共享板读写图 |
|---|---|---|
| 是什么 | **谁被创造**(父 spawn 子的边) | **谁和谁说话**(读 / 写同一路径) |
| 纪律 | 刻意简单:fork-join(v1=join-all;quorum/continuation 是同一可重入机制的后续升级) | 刻意自由:任意图 |
| 调度 | 不背调度(no-scheduling 不变量) | stigmergic:异步、有损、无握手,**不需要调度器** |
| 在本实验 | 记录分解结构(§6 ①) | **主测的涌现在这里**(§6 ②③) |

**关键:软图不逃离同步阻塞,它只承载板能 stigmergic 承载的协调**(异步、有损、无握手:读当前状态→行动→写)。它**承载不了** streaming / pipeline(有序、完整、有握手)——那要求事先商定协议 = 强加协调 = 涌现的反面,**正确地落在范围之外**,不是"交给板"。

> 两棵在硬图上无边相连的独立 fork-join 子树,完全可以在软图上通过读写同一些键稠密协作。**spawn-DAG 扁平不再等于"没涌现",而是"涌现转移到了软图,去那张图看"。**

**软图的衬底 = 共享板(`shared/` 目录,路径寻址),不是另造的黑板。** 拒 blackboard 拒的是它的认领 / 防伪 / 身份机器(解我们没有的问题,架构 §0);stigmergic 复用的介质就是文件 cap 对 `shared/` 的读写。memoization 要省,查必须 **O(1) 路径查**:"扫日志"是 O(n),会把想省掉的超线性重新引回来——所以 agent 的查询路径是共享板,不是 eventstore(eventstore 只是软图的**度量**数据源,§8/§11.3)。路径寻址、路径由 agent 任选是故意的(架构 §3):§6 ③ 的**寻址约定 = 涌现出来的路径方案**——它 load-bearing 是**经济学强制**(路径不一致 → 兄弟找不到 → memoization 一分不省),不是锦上添花。

---

## 6. 预测的涌现(按惊讶度 / 有无先例排)

**① 分解树贴合调用图**(最不惊讶,强先例)。spawn-DAG 收敛到问题的递归结构;事前未知、事后可验。住在硬图。

**② 板上记忆化**(中等,先例扎实)。节点 spawn 重算前先查板、算完回贴。读写图与最优共享 DAG 重叠。先例:蚂蚁信息素(查板=循迹)、Hearsay-II 黑板系统、GP 的 ADF 模块化。住在软图。

**③ 共享寻址约定**(真正的奖品,LLM 上没干净见过)。这是 ② 的**隐藏前提**:要复用兄弟的结果,必须用**和它一样的方式命名**子问题(`personA@placeP@timeT` / 子问题规范形),它才找得到。这个地址方案我们**没给**,必须被约定出来——这就是 norm 涌现落地成可测的东西,且直接检验它的两个前提(**绑定**=evo 提拔、**复发感知**=跨轮记忆)。

**④ 行为分化**(最思辨,无 LLM 先例,"想象不出内容"的那种)。只有一个通用 role(架构 §2.5),在 evo 压力下,**同一 role 会不会发展出专化行为**——有的 scriptio 主要往板贴(索引者)、有的主要查(消费者)、有的交叉核对(校验者)?这不是系统 spawn 预定义的角色类型,而是**同一 role 的行为在约定里漂出分工**。**能预测"会分化",预测不出"分化成什么"——那个想象不出来,正是"系统找到你没法 author 的结构"。**

> 副产品:LLM 原子步偶尔算错 → "贴板前交叉核对"可能作为**校验 norm** 涌现。引入 capability 噪声,当副产品看,别当主线。

---

## 7. control vs treatment

| | control(实验 A) | treatment(实验 B) |
|---|---|---|
| 跨轮记忆 / evo-optimizer | **关** | **开** |
| 每轮的寻址约定 | 各轮可能各发明、互不兼容 → 复用失败 | evo 把发现的约定**提拔进 seed role** → 跨轮结晶 |
| schema 熵(操作化见 §8) | 每轮重新发明 → 跨轮映射一致率停在随机水平 | **跨轮结晶** → 一致率上升、熵收敛 |

**两臂之差在跨轮,不在轮内**:约定可经垂直通道(spawn prompt,§11.8)在轮内传播,control 轮内也可能收敛;treatment 独有的是**跨轮结晶**(evo 提拔,开局即有上一轮的约定)。这把"独立 N 轮 = control / 反馈 = treatment,有没有收敛意识"做成了一条可画出来的曲线。

**bilevel = 一个 role,两个层(不是两个角色种群):**

- **对象层 scriptio** 装配「任务块 + credit」,单一目标=完成任务;对 evo 只读,只持**弱提议权 = 申诉 / 症状权**(报"我重算了""这 prompt 有歧义"),**不是补丁提交权**(写 evo diff 会让 role 懂架构、分心)。
- **meta 层 scriptio** 是**同一个通用 role**(架构 §2.5),被装配「grievance + 留出结果」,目标=改进 evo、按留出成功率打分;做症状→evo diff 的诊断处方。
- **objective-separation 用装配上下文实现,不用角色分类**:没有任何一个 scriptio 同时背两个目标 → 不重新引入 Goodhart。**"meta 层"是仪器**(开 / 关 = treatment / control),不是一个角色。
- 产物经 **validation 闸**(只在 optimizer 没见过的留出任务上也提升 sharing-efficiency 才 ship)落库。同一 role 意味着改 evo 也改 optimizer 自己(self-improving),validation 闸把它锚在对象层表现上,防自肥漂移。
- control 臂 evo 冻结**连带 context fn 冻结**——通道清单整体被 clamp(§11.8);treatment 里 context fn 演化(加宽边界注入)是被测 policy 的一部分,且是最可观测的形态(evo bundle 里可 diff 的代码,架构 §2.7)。

---

## 8. 度量、判赢、informative 的 null

**schema 熵不做盲句法聚类,定义在"规范子问题 → 键"的映射上**(借植入 GT:规范子问题空间已知、可枚举,§4.4)。寻址约定的定义本来就是"所有人共享同一个 *子问题→键* 函数"。轮内度量完全不解析键;跨轮比较需要抽象出**键形**,但归纳是 **GT 引导、观测侧、机械**的——用生成器给的实体表把键中实体替换成槽位(`alice@cafe@t14` → `NAME@PLACE@TIME`),不依赖实验者的正则想象,更**不构成对 agent 的任何约束**(机制面键永远是任意字符串)。盲句法模板聚类仍拒(把"什么算同一个约定"交给实验者正则 = author 偏置),只留次级诊断。

- **轮内形成度 = H(key | 子问题)**:对每个规范子问题,统计本轮它被存到几个不同的键下,条件熵对子问题取平均;完美约定 ⟺ 0。反向补 **H(子问题 | key)** 测碰撞(不同子问题挤同一键 = overwrite 互踩,§11.6a 认领的代价)。两条一起 ≈ "键方案是不是一个好编码"。
- **跨轮结晶 = 键形跨轮一致率**(GT 归纳模板的轮间分布一致性 / JSD)。**各轮任务实例必须新生成**——否则 treatment 的 evo 可把具体答案键提拔进 seed,变成答案泄漏而非约定结晶;实例一新,能跨轮延续的只剩键形。**这是 treatment 效应的主判据**(§7:control 轮内也可能收敛,两臂之差只在跨轮)。
- **公示板模式判阳性**:"答案放进路径、靠 `list_files` 全扫板"也是一种寻址约定(路径即载荷、list 即查询),度量必须认它——为此子问题匹配对 **路径与文件值双做**(此模式下 value 可能为空)。它有自己的经济学天花板(板越大全扫越贵);若 agent 停留于此且在预算内跑通,是发现,不是测量失败。
- **防退化塌缩,与功能量联判**:熵低不等于赢(所有人只写一个路径、或几乎不写,熵也是 0)。schema 熵必须与 **sharing-efficiency / 跨写者命中率**(`read_file` 命中且值是**别的** scriptio 写的比例)联判——低熵 + 高跨写者命中 = 约定;低熵 + 低命中 = 退化塌缩。
- **软图负载探针**:读写图密度 + 重写率;涌现读写图 ∩ 最优记忆化 DAG 的重叠率。
- **数据源**:写历史来自 **append-only 事件日志**(每次 finalize 发 `file.flushed` 事件,payload 含写清单:≤4 KB 小值 inline,否则 `value_sha256` + blob;共享板只存当前态,per-file last-flush-wins);读历史(`read_file` 命中 / miss、`list_files` 调用及前缀)来自 flush 事件的读清单(§11.2,`file.ready` 快照时记录)。二者只作观测、不作唤醒(§11.3)。写→子问题靠 GT 机匹配(§4.4),**不走 LLM judge**。对不回任何子问题的写单独记一类("非 memo 写入"),本身是有信息的观测。(superseded:曾用版本化 KV 后端 / on-disk version sidecar;写历史现全在事件日志。)
- **判 treatment 起效:** 跨轮映射一致率上升 + sharing-efficiency 单调升 + evo 里出现一条被提拔的"查板 / 命名"规则(role prompt 或 context fn 的 diff)。
- **顺带验 bilevel:** optimizer 能否把"我重算了"的反复 grievance 归因、提拔成 role 修订(**meta credit-assignment 在这里可验**,因为最优共享给了干净的归因信号 —— 见 §10 这是最难的部分)。
- **informative 的 null:** 全 clamp 后 agent 仍各算各的、烧光 credit、从不查板,或查了但命名不兼容、复用失败 → "即便梯度拉满,当前 LLM 不自发产生 stigmergic 记忆化" → 把能力缺口精确定位在"识别子问题等价 + 约定地址"。**这是强否定,不是没走运。** 模型档位是记录在案的仪器变量;预算允许时双模型各跑(候选:本地 gemma4 / deepseek v4),null 归因更强——都失败 = 当前档位能力缺口,一成一败 = 定位到能力阈值。

统计细节(小样本熵估计的偏置修正、以最大簇占比等稳健统计量替代裸熵)= 实现期标定,非设计期。

---

## 9. 先例 / 谱系

- **stigmergic 复用 / 记忆化**(机制有深厚先例,但 LLM regime 空白):蚂蚁信息素最短路、Hearsay-II 黑板系统(1970s–80s)、Koza GP 的 ADF 模块化(复用结构在成本梯度下被演化出来)。
- **本实验的位置:** precedented mechanism, unclaimed regime —— 没人干净地让一群 LLM agent 自己长出记忆化 + 寻址约定。这是理想的赌:机制被反复验证过,只剩"LLM 有没有能力利用这个梯度"一个未知。
- 拓扑 / 收敛 baseline:MacNet / DyLAN(精确引文待核)。

---

## 10. 开放 / 暂缓

- **最难的承重点:meta credit-assignment** —— round N 由 role R 提的议,被采纳后 N+1..N+k 的 sharing-efficiency 变化如何归因回它(延迟 + 混淆)。归因做不出 → optimizer 退化成 accept-all(噪声)或 evo 空间随机搜。**整套能否转起来押在这里。** 本任务因有最优共享的 ground truth,归因信号比一般任务干净,是先攻它的理由。
- **validation 闸的留出集**怎么取(同分布、optimizer 没见过、且闸自身不被 Goodhart),待定。
- **可重入父 + credit 已收敛**:重建触发见 §11.4;credit = amount 一个量(架构 §2.1,替代方案的否决记录见架构 §7)。**残留仅标定**(叶子 amount 地板、每次重入的 amount 成本)= 实现期调,非设计期。
- **claim-only 已拍板**(§11.6,含 scalar-overwrite / 不透明 value 两个子决定 + falsification 挂钩)。
- **WIP 闭环**(架构 §8)仍暂缓,与本实验解耦。

---

## 11. 衬底决策(2026-07-01/02 设计对话收敛;2026-07-02 文件/目录模型定稿)

本节把 A2(可重入父 + 共享板)相关的一串衬底决策钉进仪器清单。**它们大多是"防止实现时反弹"的红线**——留在对话里,下次实现极易把 write-through 留着、或把交替 serialize 掉、或让 DAG 去观测事件里捋。锚定架构文档的名词(§1)、credit(§2.1)、存储分层(§3)与 **§2.6 终态两轴**。

**as-built(2026-07-02)**:板 = `SharedDirCapability`(共享目录);任务衬底 `repo/` 由 `GitWorkspaceCapability` 建立(pinned repo_root);法证语料由 `CorpusCapability` 物化只读进 `repo/corpus/`,保持板面洁净以利 memoization 测量。flush_seq 已改为全局单调跨进程原子计数(修 M1 per-job 碰撞)。credit clamp 已实现:spawn 扣 spawn_cost,父预算按子树分配并留自保,叶子 amount 地板 = role.min_cost。法证 §4.4 任务已端到端真机跑通。

### 11.1 共享范围 = per-spawn-tree,不是 per-job,也不是全局

共享板(架构 §3 的文件 cap)是软图(§5)的衬底。**"谁跟谁共享同一命名空间"本身是实验变量**,不能随手设成全局:寻址约定(§6③,主因变量)只在共享命名空间里才有意义。

- **正确 scope = 每棵 spawn 树一个根目录**,根在根节点 spawn 时生成、被所有子孙继承 → 兄弟能跨节点互查 memo,但**跨轮隔离**(多轮叠加算 consensus-DAG 时每轮是干净独立样本)。
- **不是** per-job(否则无跨节点共享,fallback 是隔离目录)。
- **不是**全局跨轮(那是"跨轮累积学习"另一个实验,会污染 consensus-DAG 测量)。
- 路径由 agent 任选 + overwrite → 全局共享会互相覆盖,所以 scope 必须实验设定;这与"hash 键天然全局安全"的内容寻址是两种东西(架构 §3,blob CAS 已删)。
- **注入通路(A2)**:`SpawnedJob.shared_root` 字段已落地(同 spawn-tree 同值);spawn 时生成/继承根 → 经 `RuntimeSpecBuilder.build(extra_env=...)` 设 `YOITSU_SHARED_ROOT` → runner 读 env 进 `ctx.resources['shared_root']` → `SharedDirCapability.setup` 消费。

### 11.2 三衬底 + buffer-and-flush 回合原子

三块挂载,**按 role,对 agent 透明**:

| 衬底 | 目录 | 语义(cap 管) |
|---|---|---|
| 任务(`repo/`) | 挂载(`GitWorkspaceCapability`) | 语料(只读,`repo/corpus/`)+ deliverable(可写);git-continuant(垂直续传,§11.8) |
| 协调板(`shared/`) | 挂载(`SharedDirCapability`) | 每 scriptio 本地快照;finalize merge-flush 回共享;兄弟只在写者 scriptio 结束后可见;§11.3 量化 |
| evo(`.yoitsu/`) | **不挂载** | role/prompt/cap-fn/context-fn 定义;对象 agent 根本没挂,"对 evo 只读"靠"不存在"强制 |

写路径分两层,**对 agent 透明**:

| 动作 | 落在哪 |
|---|---|
| `write_file` / `read_file`(**tool**,`shared/` 前缀) | **只碰本 scriptio 本地快照** |
| setup(cap) | 从共享根**快照** seed 本地 |
| finalize(**fn**) | 把本地新文件 **merge flush 到共享根**(逐文件 last-flush-wins),发 `file.flushed` 事件进 eventstore |

- scriptio 视角:写后读走本地快照,**根本不必知道落在哪**。读 = 启动快照 ∪ 自己的写。
- **结构性强制回合原子**:tool **够不到**共享盘,只有 finalize 能写、且只在成功时写 → 崩在 finalize 前,写全丢,共享板不被半截 memo 污染。副作用叠加压力(长 scriptio 没法中途 checkpoint → 被推向更短回合 → 更细分解)。
- **共享板只存当前态**(per-file last-flush-wins)。**全部写历史活在 append-only 事件日志**:每次 finalize 发 `file.flushed` 事件,payload 含写清单(路径 + 值:≤4 KB inline,否则 `value_sha256` + blob)。(superseded:曾用版本化 KV 后端 + on-disk version sidecar;史料现全在事件日志。)
- **`file.ready` 事件**:setup 快照时发,记 `snapshot_flush_seq`(reader 建快照时可见的最高 flush 序号;跨写者命中归因靠它无歧义重建)。
- **flush 事件 payload = 测量通道**:**写清单**(路径 + 值或 hash)+ **读清单**(`read_file` 命中 / miss、`list_files` 调用及前缀)。读发生在本地快照上,只能由 cap 本地记录、随 finalize 一起报。§8 的软图重建全靠这两份清单。
- **flush_seq 全局单调**:跨进程原子计数(修 M1 per-job 碰撞,之前落在 `ctx.resources` 导致并发 scriptio 均产 flush_seq=1,观测定序作废)。writer_id/flush_seq 仅在事件日志(观测侧),**永不给 agent**。
- **承重 ordering 不变量**:flush(finalize)及其 `file.flushed` 事件**必须 happen-before `agent.job.completed` 发射**。否则父在 completed 上醒来 → 读共享板 → flush 未发生 → 读到旧板、误判子无产出。`SharedDirCapability.finalize` 做 flush 且**不得吞异常**。

### 11.3 文件事件只作观测,不作唤醒;跨 scriptio 只有 flush 后可见

git 与文件 cap 操作**正常发事件**进 eventstore(架构 §3)——这是软图的度量数据源(§8)与 lineage 记录。但两条边界钉死:

1. **文件事件不是唤醒信号。** 能唤醒父的只有一类信号:子进程退出(程序性 terminal,架构 §2.6)。DAG 重建也只骑程序性 lineage 终态,永不碰文件/git 观测事件(§11.4)。
2. **跨 scriptio 的共享板内容只在 flush 后可见**(§11.2:tool 只碰本地快照,finalize 才上共享板)。mid-run 的写对兄弟不可见。
3. **eventstore 不给 agent 读**(运行期无此工具;否决记录):① live 读 = mid-run 可见性复活,busy-wait 换了个文件;② 事件自带 scriptio 身份,等于系统侧塞回 §11.6(b) 故意不给的 provenance;③ 终态 summary 对兄弟可见 = 第二块自由文本板,约定会漏进不被主因变量覆盖的通道(归因角度见 §11.8)。约定的 discovery 走 `list_files`(板面模仿,stigmergy 本义:闻到信息素不需要知道谁留的);边界注入的加宽走 context fn 演化(架构 §2.7,treatment 的被测 policy)。

后果:**没有 mid-run 的活通信**。两个 agent 想"运行中经共享板通信",只能靠**父交替启动 scriptio** 实现(A 跑完 flush → 父在 A 的 completed 上醒来 → 启 B,B 的 setup 快照已含 A 的写)。这是有意抬高压力——堵死"单进程内 busy-wait 长轮询"这条逃生路。

**量化通信是刻度,不是漏洞。** 交替 + context fn 重建让共享板在极限上逼近一条活通道——但设计不禁止通信,只给通信**定价、定粒度**(BSP superstep 式:一步 = 一个 scriptio 生命周期,价格 = spawn 固定成本 + 一笔 amount,架构 §2.1、§11.7)。量化同时保住两个 live 给不了的性质:每步内世界快照一致(agent 无并发推理负担),每次通信在事件里留痕(软图可测)。

### 11.4 可重入父 = 父的下一个 scriptio(日志即真相,control 只 spawn)

11.3 定了文件事件不唤醒后,值得醒来的只剩一类信号:**子进程退出**(程序性 terminal,架构 §2.6)。可重入父塌成最简形状:

> **子进程退出 → palimpsest(job-control 服务)判断:该父这一叉的子是否全退出(terminal)?全齐 → 启动父的下一个 scriptio(注入子结果)→ 父据子结果决定再 spawn 或退出。trenni 把这些 lineage 事件记进 log + DAG。**

- **palimpsest 是 scriptio 生命周期的权威,不另存计数器。** 它启动每个 scriptio、持所有进程句柄,故"这一叉子回齐没"**直接可见**——不必另存一个会跟真相分叉的计数(reentrant 下还身份含混)。trenni 的 log 是 **durable 记录 + 崩溃恢复源**(palimpsest 重启从 log 重建 running 视图),不是判断前置。**不发 handle**(WRC 已否决,架构 §7)。
- **control 面只 `spawn`。** yield/terminal **不声明,靠推断**:退出时还有未 terminal 的子 = 会被再唤醒(≈yield);没有 = 必然终结(≈terminal,文件事件不唤醒故无他物能唤醒它,§11.3)。palimpsest 唯一可变状态 = `running:{scriptio→进程句柄}`(防重复启动 + 到储备线进终局回合、不配合就杀,架构 §2.8)。
- **v1 = join-all**:触发 = 一叉子**全部** terminal。这不是焊进底座的 policy,是 fork 的**自然闭合**(dataflow:输入到齐才 fire)。`AllCondition` 作为**调度原语删掉**——它不再是"静态 join job + 固定子列表",而是"父叉回齐→启父的下一个 scriptio"从日志导出;**join job 这个独立 job 类型也删**(join 就是父的下一个 scriptio)。**quorum(提前唤醒)+ cancel 是真实-LLM 阶段升级,v1 不做**,故 v1 连 cancel 都不上。
- **结果/终态事件双用**:既是唤醒触发,又是 **DAG 重建的节点/边**,留作**一等 lineage 事件**。**DAG 只骑程序性 lineage 终态,永不碰观测事件。**
- 留着的机械件:**合并(coalescing)**(一阵 completion 别爆一阵 spawn)。
- **交替必须被 agent 发现,系统不得 serialize**(红线)。底座只提供 边界可见共享板 + 可重入父两个 mechanism;父**选择**串行读写是要测的涌现 policy,写 serializer = 把答案烤进底座。

### 11.5 程序性 vs 语义两轴(架构 §2.6),credit 与终止都不骑语义

架构 §2.6 把终态拆成两轴:

| 轴 | 是什么 | 谁权威 | 驱动什么 |
|---|---|---|---|
| **程序性** | **子进程退出**(任何原因;§2.6 无洞) | 系统(palimpsest 持句柄 + 事件记录) | **job 终态 + DAG 真值 + 唤醒父** |
| **语义** | agent 声称完成 / 自爆 / WIP | 外部 done 权威(判官 / scorer,架构 §2.4;**summary 非终态证据**) | 父读语义轴决定 重 spawn / 接受 / 上抛 |

> **权威的 scope 分两层**:**顶层收敛**由 scorer/判官门控(根节点 done);**非根父**读语义轴自决 respawn/接受/上抛,但**其结果最终仍受顶层 scorer 门控**——父不是 done 权威,只是语义轴的消费者/驱动者。

**终止不是付款点,credit 也不是终止量。** 终止 = 进程退出(程序性,中心可见);credit = amount 只做资源门控(架构 §2.1),与语义、与终止都**无关**。于是 "LLM 自爆" = 进程正常退 + 语义失败 → 不影响任何账、**终止对语义质量鲁棒**。

### 11.6 board 装"声称的结果"非"验证的结果"(claim-only,已拍板)

11.2 的 flush 门在**程序性**成功 → 一个程序性完成、语义却错/自爆的回合的写**会照样上板**。兄弟 mid-run **拿不到 GT、无法验证**这条 memo。于是"**要不要信这条 memo**"落进软图,成为**可能涌现**的约定的一部分——memoization = 查板 **+(可能)评估可信度**。

**拍板 claim-only**,三条收敛理由(第一条决定性):

1. **mechanism-not-policy(决定性):** verified-only = 系统替 agent 做交叉核对 = 把 §6 那条"**可能**涌现的校验 norm"预先焊进底座,和 `wait_for=quorum(k)` 同类政策泄漏。
2. **trivial-leaf clamp 使之安全:** §4 刻意选平凡叶子 → 错 memo 天然稀少;v1 测**命名/复用**,不测信任。
3. **干净模型:** verified-only 要把 flush 挪到父/judge 判后,打破 §11.2"子 finalize 即 flush"、把落盘拖到跨节点。

连带两个子决定:

- **(a) 板保持 scalar-overwrite(一路径一值、后写覆盖),不做 multi-value。** multi-value 会**额外**要求涌现一套"reconcile 冲突 claim"的第二层约定,过载主变量(应**只隔离寻址约定**)。代价认领:**错 memo 静默覆盖对 memo**——trivial-leaf clamp 下可接受;memo 投票(trust-via-agreement)= v2。
- **(b) 文件 value 保持不透明字节,系统不加 provenance envelope。** agent 想给 memo 判信任,自己往文件内容里写 provenance;系统共享板越纯(`path→bytes`)越是 mechanism。provenance 若涌现,是 agent 在文件内容里约定出来的,不是系统给的。writer_id/flush_seq 仅在事件日志(观测侧),**永不给 agent**。

> **v1 不把 flush_seq / writer 信息暴露给 agent**(红线——那等于系统发 provenance,违 (b));把暴露做成开关,正是 v2 multi-value / memo 投票实验的现成旋钮。

> **falsification 挂钩:** 若 v1 的 null 长成"board 被错答污染跑不动"而**非**"没长出命名约定",说明 trivial-leaf clamp 没夹紧(叶子没那么平凡)→ 回调任务(让叶子更平凡),**不是**回来加 verified-only。

### 11.7 回合固定成本必须钳得远小于超线性收益

每个回合 = 一次子进程 spawn = 固定开销。若它相对超线性收益太贵,agent 永不选交替、只并发冗余算 → 分不清"LLM 想不到 memoization"和"memoization 在此成本比下本就不划算"。**回合成本项进 §1 的 clamp 清单**(否则 null 不可解读:仪器 vs 能力)。它同时是 §11.3"量化通信"的价格旋钮:回合越便宜,共享板越逼近活通道——这个旋钮拧到哪,是标定问题,不是原则问题。**credit clamp 已实现**:spawn 扣 spawn_cost,父预算按子树分配并留自保,叶子 amount 地板 = role.min_cost(§4.3)——修 round-5 爆炸前置条件。

### 11.8 轮内跨 scriptio 通道清单(受控变量)与三层节奏

约定能经哪些通道传播,是仪器的受控变量——**通道清单必须可枚举,加通道 = 改仪器**。轮内跨 scriptio 只有四条,刻意稀疏:

| 通道 | 方向 | 载荷 |
|---|---|---|
| spawn 注入 | 父→子,出生时一次 | goal 文本 + credit(约定的**垂直**传播) |
| 终态结果注入 | 子→父,死亡时一次 | 子 outcome(context fn 投影,架构 §2.7) |
| 共享板(`shared/`) | 兄弟↔兄弟,**唯一水平通道** | memo 值 + 路径形本身(约定的**水平**传播,discovery 靠 `list_files`) |
| repo/git | 同一委派身份线前后续传 | 严格说不算跨委派单元通信(§4.1) |

三层节奏,各有各的价,不可互换:

| 节奏 | 能过什么 | 价 |
|---|---|---|
| mid-run | **无**(焊死:无 eventstore / 共享盘读取工具,§11.3、架构 §2.7) | — |
| scriptio 边界 | 共享板 flush(`file.flushed`)→ 快照(`file.ready`);context fn 注入 | spawn 固定成本 + 一笔 amount(§11.7 clamp) |
| 轮边界 | evo diff(role prompt、context fn) | validation 闸 + 一轮延迟 |

约定传播因此只有三条路——**垂直**(spawn prompt)、**水平**(板面模仿)、**跨轮**(evo 提拔,仅 treatment)——各有可区分的度量签名:路径形沿子树聚集 vs 全树同形 vs 开局即有。"约定从哪来"的归因靠这个可枚举性,这也是 eventstore 不给读的深层理由(§11.3:多一条通道 = 归因搅浑)。control 臂 evo 冻结连带 context fn 冻结,清单整体被 clamp;treatment 里 context fn 演化是被测 policy 的一部分。

### 11.9 标定与仪器修正日志(2026-07-03,融自 v1-roadmap)

前身规划 `v1-roadmap.md` 的 §1 修复已全部落地、§2 标定已跑出首个真信号,结论折入此处;前向计划移至 `v1-next-plan.md`。

**§1 scale-up 前修复(done)** — ① `SpawnHandler.expand` 无条件拒绝 `distributable=B·(1−ρ)−sc·k ≤ 0` 的 spawn(父付不起,与 role_reader/floor 解耦);② `LocalOrchestrator` 有 bundle_workspace 时接真 `RoleManager`,本地路生效 min_cost 地板**与 max_cost 天花板(0.50)**;③ `list_files` 改**递归**返回相对路径(消除对扁平寻址键的隐性偏袒,§6③ 因变量必须无此偏置)。

**仪器 bug:needle 前置(critical,已修)** — `gen_forensic_case` 按创建顺序发 doc_id、planted(答案)doc 先建 → 全拿低号 d001..;语料以 `corpus/<doc_id>.txt` 排序暴露,`list_files` 排序返回,**needle 全堆在列表最前**(seed11:planted=d001..d008 of 150)。原 `rng.shuffle` 只洗内存 tuple、没洗 id→文件映射,§3「上下文退化超线性」压力**从未真正生效**。修:先 shuffle 再按最终位置发 id 并 remap 全部引用(fact_chain/doc_map/docs_tuple;ground_truth/scorer 自动跟随;subproblem_list/memo_dag 按 canonical 键、免疫 remap)。修后 planted 撒满 0..149。**教训**:凡是 agent 通过排序列表导航的语料,顺序即偏置——洗牌必须洗它真正看见的那个序。

**首个真信号 = M2 基线(deepseek-v4-flash, seed11, n_q=4, n_docs=150, 无跨轮反馈)** — 修 bug + 纯机制 prompt 后,**分解与 `shared/` 寻址约定自发涌现**:agent 把语料按区间切(spawn k=5:d001–030…d121–150)、children 写 `shared/batchN.txt`(§6③ 约定结晶)、两层 spawn 树、credit clamp 把 30 个请求 children 夹到 12 个不爆炸;富分解时解对。n=8 统计:**自发分解 3/8≈38%,解对 1/8≈13%,寻址约定稳定出现 1/8;非分解轮 0/5 解出(分解已是成功必要条件)**。失败模式:`answers.json` 根本没写(搜索超时或分解后未走到组装),非「答案写错」。这是 control 臂「无结晶时涌现存在但不可靠」的经验锚。

**coupling 语义修正** — `coupling_factor=1` 与 `=0` **等价**(n_groups=n_q,每题私有 hub、零共享);真正的记忆化 A/B 是 **0 vs ≥2**(cf=2:4 题共 2 hub)。前期「coupling 0 vs 1 无差异」系两臂本同所致,非阴性结果。§4.4 的 memo_dag 共享须以 cf≥2 生成。
