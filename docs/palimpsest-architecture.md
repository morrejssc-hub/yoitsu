# Palimpsest 委派架构(Gen-2 目标设计)

> **TARGET 设计,非 as-built。** 迁移状态见 `README.md`(唯一状态源)。
> 2026-06-30 设计对话定稿;2026-07-01/02 的收敛修订已并入正文,已否决的替代方案收在 §7。WIP 闭环暂缓,见 §8。
> 本文是「自主委派涌现结构」实验的概念层:名词、spawn/done 机制、存储分层、workspace 模型。v1 实验对它的 instantiation 见 `experiment-v1-emergent-memoization.md`。

---

## 0. 路线选择:涌现活在 spawn 拓扑 + 共享板

自组织文献收敛到 stigmergy/blackboard(不直连、读写共享环境 + 单写者 + 命名空间隔离),其根因是**成员匿名/联邦**——没有对方引用,只能间接寻址。本系统**不具备**这个约束:父亲手 spawn 子,持有引用;且**没有空闲单元、没有认领**——所有 scriptio 由 palimpsest 显式启动,"认领"无主语。

因此**不引入认领市场**,也不搬 blackboard 的身份/防伪机器(那解的是我们没有的问题)。涌现活在两处:**spawn 拓扑**(硬图:agent 自决 spawn 什么、连成什么图)与**共享板读写**(软图:stigmergic 内容复用,只取共享介质、不取认领,见 v1 §5)。只保留两条会真正迁移的纪律:**客观裁决(判官)** 防退化,**有界执行单元(credit/超时)** 防发散。

> 反面教材:直接委派(orchestrator-worker)是工业界主流(LangGraph/CrewAI/AutoGen/Swarm/Claude subagent),不是没人做、也不难。自组织语料"没有直接委派"只是因为那批项目刻意不要 leader。**我们要的稀薄之物是「涌现的委派结构」,不是「直接委派」本身。**

---

## 1. 名词

三层分工:**palimpsest** = job-control 服务(round-agnostic 机制,K8s 地位)/ **trenni** = 轮次 + 记录 + DAG(round-aware 实验 harness,坐其上)/ **evo** = role、cap、context-fn 的定义(context fn 的边界纪律见 §2.7)。**role/cap/credit-定义不属于 palimpsest,属 evo。**

| 术语 | 指代 | 关键性质 |
|---|---|---|
| **palimpsest** | **job-control 服务**(K8s 地位):收 spawn 事件 → 判断启动条件(v1=join-all 回齐)→ 启动 scriptio → 管其进程生命周期 | **看不到轮次**、纯 mechanism;一轮内常驻;**不持 role/cap/credit 定义** |
| **scriptio** | palimpsest **启动的一次执行**(≈ pod)= 一个 subprocess 生命周期 | 易逝;可重入父 = 同一委派身份的 scriptio_前 + scriptio_后,靠 rehydrate context-fn(evo)桥接 |
| **subprocess** | 一个 scriptio 的 OS 级实现(worker 模式,由 palimpsest 服务启动) | 纯机械底座 |
| **trenni** | **轮次控制 + lineage 记录(JSONL log)+ DAG** | round-aware;坐在 palimpsest 之上;实验 harness 层,非底座机制 |
| **continuant(委派身份线)** | "同一委派单元跨多个 scriptio" 这条身份线 | **不是模块、不是活对象**;= DAG 里一个 node-id,历次 scriptio 共享它;行为由 evo 的 rehydrate context-fn 实现 |
| **workspace(组合目录)** | 交给一个 scriptio 的**完整自洽视图** = `.yoitsu/`(不挂载对象 agent)+ `repo/`(GitWorkspaceCapability worktree,含 `corpus/`)+ `shared/`(SharedDirCapability 本地快照) | 每 scriptio 现装现弃;**组合根本身不版本化** |
| **backing store(背衬存储)** | workspace 背后的持久真相:eventstore(JSONL,衬底)+ git(evo bundle / repo)+ 共享板根目录 | 跨 scriptio 存活;层次见 §3 |
| **credit** | 可委派的**工作强度额度** = amount(token/迭代曲线和,起步用 token) | spawn 时劈分;归零=资源上限触发强杀;**与终止无关**(终止=进程退出,§2.6) |
| **assemble / harvest** | palimpsest 物化 / 收割一个 workspace 的两个动作 | 见 §6 |

> **palimpsest 本义 = 承载多层文字的羊皮纸**,正对应"管理/承载所有 scriptio 层的 job-control 服务";单次执行 = scriptio(抄本学"羊皮纸上一层文字")。
> 行文约定:"父/子"指**委派身份线**(continuant),不是服务;job-control 动作(启动、持句柄、判条件、强杀)的主语是 palimpsest,轮次/记录/DAG 的主语是 trenni。

---

## 2. spawn / done 机制

### 2.1 credit = amount 一个量

父 spawn 子时,劈一块 **amount** 给它。amount = 可烧资源(token/迭代曲线和,起步用 token),承担三件事:

1. **递归控制** —— 给多少 amount 由父决定;给 0 = 叶子不准递归;不给同 role = 不能自我 spawn。
2. **深度有界** —— amount 耗尽自然终止,**取代武断的 `max_spawn_depth`**(那是创可贴,非设计);也是可重入父不发散的兜底(§2.3)。
3. **防 hang** —— 子进程死循环 → amount 烧到储备线 → 终局回合(§2.8),不配合 / 挂起则强杀 → 进程退出 = 程序性 terminal(§2.6)。

**终止不是 credit 的事。** "全树静了没"对 palimpsest **直接可见**——它启动每个 scriptio、持所有进程句柄;trenni 的 log 是 durable 记录 + 崩溃恢复源,**不存计数器、不发 handle**(早期 WRC/双 facet 方案已否决,见 §7)。credit 只管资源门控,与终止解耦。

**allocation:** 只有 amount 要分,且**只在做成"显式报数字"时才有 agent 负担**——规避见 §2.2。父自留非零份、余量在子间按需分;守恒(总和不超父剩余)由系统钳制,agent 永不碰算术。

### 2.2 credit 的关键纪律:enforcement 永远系统硬来,allocation 才可 agent 介入

- **执行(资源上限 + 守恒)是正确性属性,绝不押在 LLM 可靠性上**:运行时在归零时杀进程、运行时保证守恒。agent 从不"做"执行。
- **分配(给每个子多少)** 才是唯一可能加 agent 负担处,且**只在做成"显式报数字"时才有负担**。规避:
  - **不让 agent 报基数**——LLM 是基数白痴、序数高手,且分配判断**本就潜伏在"分解"动作里**(决定 spawn 谁做什么,已隐含谁大谁小)。
  - **分层**(单一 role,§2.5,故无 per-role 档):① **单一默认预算**——系统发,常见路径 **agent 零负担** → ② 可选**序数微调**——agent 说"这个是难点",系统翻译成数字 → ③ 系统**钳制 + 守恒 + 自留**——超发自动钳到"剩余减地板",agent 永不碰算术。
  - **先上默认档**:终止(§2.6,进程退出)与分配质量**完全无关**,所以可先发笨版,测到浪费再加序数微调,**永不上"agent 报数字"档**。
- 原则:**agent 的认知本身是稀缺额度**。研究靶子是涌现委派结构,不是涌现预算术——别把 agent 注意力花在 credit 算术(管道)上,留给"谁该被委派、做什么"(结构)。

### 2.3 可重入父 = 父的下一个 scriptio(join-all 是它的 v1 形态)

**父的延续不是挂起的进程,而是一个新 scriptio**——从背衬存储重建 repo 状态 + 注入子结果。父前后两个 scriptio、同一委派身份线。现有 join rehydration 即此:读半在 `palimpsest/job/event_log.py`,注入在 `trenni/local_orchestrator.py` 的 `_rehydrate_join`。

**没有 handle 记账,没有 yield/terminal 声明。** "父这一叉的子回齐了没"由 palimpsest 判(它持所有进程句柄;v1 §11.4);回齐 → 启动父的**下一个 scriptio**、注入子结果。父的新 scriptio 据注入的子结果(context fn 投影,§2.7)决定:**再 spawn**(reentrancy,又一叉,回齐再唤醒)或**直接退出**(没有 outstanding 子 → 自动 terminal → 向上传播)。于是:

- **"yield"** = scriptio 退出时还有未 terminal 的子 → 会被再唤醒。**推断出来的,不是声明的。**
- **"terminal"** = scriptio 退出时没有 outstanding 子 → 没有任何东西能再唤醒它(唤醒信号只有子进程退出,KV/git 的 cap 事件不唤醒,v1 §11.3),必然终结。

控制面因此只剩 **`spawn`**。不发散的兜底是 **amount**(每次重入烧一笔,耗尽进终局回合后终止,§2.8)。

**v1 = join-all**:唤醒触发 = "这一叉的子**全部** terminal"。这不是焊进底座的 policy,而是 fork 的**自然闭合**(一个 node 的输入到齐才 fire,dataflow 语义)。**quorum = 提前唤醒 + cancel laggard,v1 不做**(故 v1 连 cancel 都不上),留给真 LLM 阶段(§2.4、v1 §11.4)。

### 2.4 判官 = 外部 done 权威

LLM 不可靠自终止(AutoGPT 式无限繁殖即反例),故 done/收敛由**客观 scorer 门控**。

> v1 用 join-all,并不像早期担心的"一个 hung/崩的子拖死整个 join"那么脆:**进程退出 = 程序性 terminal**(§2.6),hung 子被 amount 烧光后强杀→退出→terminal,崩溃子进程退出→terminal,join 都能推进。**quorum + judge-survivors**(凑够 k→判官挑幸存者→杀其余)是真实-LLM 阶段的升级,需要 cancel,v1 暂不做。

### 2.5 单一通用 role(最简形态)

本单元只有**一个通用 role**,**不分 planner/actor**(后者是旧 factorio evo 遗留;预先拍死"谁分解、谁执行"会抹掉本该涌现的分工)。role 定义不变,行为由 **scriptio 的装配上下文**特化:

- 装配「任务块 + credit」→ 干活,撞到装不下就 spawn 分裂(work / split)。
- 重建为父(可重入,§2.3)装配「子结果」→ 整合或续传(join / continuation)。
- (实验 treatment)装配「grievance + 留出结果」→ 提议改 evo(meta 层,见 v1 §7)。

> 三种"角色"是同一 role 的不同装配,不是三个 role——差异在 context fn 装配什么,不在 role 分类。**imposed 的是层与仪器,emergent 的是层内的角色分化(谁专做什么由约定漂出,不由系统预定义)。**

**塌不掉、且本就不是 role 的只有系统基建**:done 权威 / scorer(§2.4,客观门控,防不终止)。它是基建,不是会被涌现出来的角色。

### 2.6 终态两轴:程序性 vs 语义(承自旧 ADR-0019/0020)

一个 scriptio 的"终态"是两个正交轴的合取:

| 轴 | 是什么 | 谁权威 | 驱动 |
|---|---|---|---|
| **程序性(procedural)** | **subprocess 退出**(任何原因:干净退出 / 崩溃 / 被 amount 烧光后强杀) | 系统 —— palimpsest 持进程句柄,**退出直接可见**;事件日志是因果权威 | job 终态 + 唤醒父(§2.3) |
| **语义(semantic)** | agent 声称完成 / 自爆 / 半成品(WIP) | **外部 done 权威**(判官 / scorer,§2.4)+ 父读之 | 收敛判定 + 父的 重 spawn / 接受 / 上抛 |

**关键:程序性 terminal = 进程退出,没有洞。** palimpsest 是子进程的父进程,**任何**退出(段错误、OOM 杀、干净退出)它都看得到 → 都是程序性 terminal → 都唤醒父。"静默失败"不是终止检测的漏洞,它**就是**一次程序性 terminal(只是没带语义结果,父读到"这个子啥也没给")。真正的 hang(永不退出)由 amount 烧光后强杀兜底。**WIP 是语义概念**(活儿没干完),不是程序性的洞——它是"拿这个半成品怎么办"(§8),与终止检测无关。

三条纪律:

1. **agent summary / 文本 ≠ 终态证据。** "是否 spawn 了 / 是否落盘了"回事件日志查。**"agent 完成 ≠ job 成功"。**
2. **credit 与终止无关。** credit(amount,§2.1)只是资源门控;终止是进程退出。所以"自爆"(进程正常退 + 语义失败)不影响任何账,父**另外**读语义轴决定后续。两件事解耦。
3. **权威产物只在 harvest / finalize flush 时成立**(§5 单写者、§6 harvest、v1 §11.2)。scriptio 在 workspace 本地的写不是权威结果,直到被收割 / flush。**"某处存在一个文件" ≠ "产出成立"**(authoritative-vs-scratch)。

### 2.7 context fn = 边界上的纯投影(fn 属 evo 可演化,边界系统焊死)

context fn 是 evo 里定义的装配函数:assemble 时从背衬存储组织一个 scriptio 的上下文(新委派 = goal + credit;rehydrate = 注入子结果,§2.3)。它是委派身份线跨 scriptio 连续性的实现载体,也是 treatment 臂里约定结晶的主要落点之一(v1 §7)——所以它**留在 evo、可被演化**:演化注入策略本身是被测 policy,且是最可观测的形态(evo bundle 里可 diff 的代码,过 validation 闸)。可演化的前提是三条边界系统焊死:

1. **时间边界**:context fn 只在 assemble 时执行一次;运行中的 scriptio 没有任何读 eventstore / 共享盘的工具。信息跨 scriptio 只能出生时进(注入)、死亡时出(flush / 终态事件)。演化只能加宽"边界上过什么",永远造不出 mid-run 可见性。
2. **隔离域在 fn 之下强制**:context fn 的可读宇宙 = 本 spawn 树的事件 + 本树 KV root,跨树 / 跨轮数据**物理不可达**(不是"seed fn 不去读")。否则 treatment 能演化出绕过 validation 闸的跨轮记忆,污染 control/treatment 的独立样本设计(v1 §7、§11.1)。
3. **纯投影**:只读、无副作用、sandbox、输出只是上下文文本——fn 不是第二个行动者。seed 版保持最小(goal + credit;join 延续加子结果),一切加宽都必须是 agent-authored 的 evo diff,可 diff、可归因。

注入宽度不用配额管:注入越多 context 越胖,超线性成本自己咬——逼出 memoization 的同一个梯度也逼出选择性注入。

### 2.8 终局回合:最后一口气只许总结(SIGTERM → SIGKILL)

amount 不烧到 0 才动手:降到**结账储备线**即进入**终局回合**——打断工具循环,注入"额度已耗光,请总结",收最后一段话再退出。同一原语两处复用:

- **运行中的 scriptio** 烧到储备线 → 原地终局回合 → 退出。语义轴从"啥也没给"变成至少有遗言(WIP 压力随之降低)。
- **父被唤醒但 amount 不足再干活** → 它的下一个 scriptio 就是**终局 scriptio**(注入子结果 + "整合上抛,不可再叉"),保证子结果永不搁浅、树不卡死。

三条纪律,防 enforcement 被磨软:

1. **预算来自预留地板**:结账储备就是这一次调用的钱,总额度不因此变大;储备线大小 = 标定参数。
2. **工具面归零**:终局回合只许文本输出,不许 spawn / `shared/` 写(已 buffer 的写照常随 finalize flush)。硬要调工具 → 拒绝并强杀。
3. **硬杀仍是兜底的兜底**:终局调用挂起 / 崩溃 → 超时强杀。§2.6"程序性 terminal = 进程退出,没有洞"一字不改——终局回合是退出前的礼貌,不是新的终止语义。

发散边界不破:终局态不可能产生新工作(不可 spawn),每次重入烧一笔的兜底(§2.3)仍成立。

---

## 3. 存储分层:衬底只有 eventstore,git 与共享板是 capability

**基础存储后端只有一个:eventstore**(append-only JSONL 事件日志)。它是系统记账的因果权威(spawn / 终态 / lineage,record-then-act 落于此)与崩溃恢复源;高频追加的访问模式也只有日志是对的。

git 与共享板 **不是衬底,是 capability**——交给 scriptio 的存储 affordance,由 cap 装配(setup)、经工具/工作区使用、finalize 结算;**两者的操作正常发事件进 eventstore**(观测 / lineage 面,v1 §8 软图度量的数据源)。

| 面 | 层 | 东西 | 为什么 |
|---|---|---|---|
| **eventstore** | 衬底(唯一基础后端) | 事件日志(JSONL) | append-only;因果权威 + 恢复源;cap 事件也落这里 |
| **git** | capability(git_workspace) | evo bundle、deliverable、repo worktree | 要 diff/history/branch 的文本树,git 甜区 |
| **共享板** | capability(file/shared) | 共享目录(`shared/`,路径→bytes,overwrite,路径由 agent 任选;工具 = `read_file`/`write_file`/`list_files`,前缀路由 `shared/` 到协调板,其余到 `repo/`);`SharedDirCapability` 实现;写历史在事件日志(`file.flushed`)而非存储层(superseded:versioned KV 后端 + sha256 键名) | 软图衬底 / memo 板(v1 §5);O(1) 路径查 |

- **共享板是路径寻址,不是内容寻址——故意的**:寻址约定(v1 主因变量)只在"路径由 agent 自己选"时才存在;内容寻址的键被 hash 焊死,无约定可涌现,且查表前必须先有内容,撑不起 memoization("查了才不用算")。代价是路径会冲突/覆盖,所以共享 scope 必须实验设定(v1 §11.1),不像 hash 天然全局安全。键 = 文件路径(允许子目录),后端 = 文件系统;寻址约定(§6③)= agents 收敛出的路径/命名方案。
- **独立 blob CAS 已删**(ADR-0015):code-like 产物归 git,共享中间结果归共享板,大块不透明产物以 URI 引用入事件。不再有第三个存储后端。

---

## 4. workspace 模型:组合目录 = 背衬存储的一次性物化视图

**交给一个 scriptio 的是一个完整组合目录**(实例视图自洽),repo 降级成其中**唯一的 git 子目录**:

```
<组合根/scriptio cwd>     ← 非 git repo,一次性脚手架
├─ .yoitsu/               ← 控制面:规范/要求/关联 evo(repo 外,可见,零污染;对象 agent 不挂载)
├─ repo/                  ← 目标 repo 的一个 git worktree(GitWorkspaceCapability;唯一版本化子树)
│   └─ corpus/            ← CorpusCapability 物化的只读语料(保持 shared/ 洁净)
└─ shared/                ← SharedDirCapability 的本地快照:setup 从共享根快照,finalize flush 回去(v1 §11.2)
                             (superseded:曾为 kv/ + VersionedLocalFsKvBackend + sha256 键名)
```

设计要点:

- **组合根本身不版本化**,是一次性脚手架;唯一 git repo 是 `repo/`。`.yoitsu`/`shared/` 是非版本化根里的普通文件,各有自己的背衬存储。**别**把组合根做成含 submodule 的 git repo(把两条血缘缝回一起,重且无收益)。
- **两层**:持久的是**背衬存储**(eventstore、git、共享板根目录,§3),易逝的是**组合视图**。这与"fork-join 父是重建的"同构——重建的父会从背衬存储**重新装配**一个新组合目录。
- **污染问题自解**:`shared/` 快照与 `.yoitsu/` 都在 `repo/` 之外,污染不了那个唯一的 repo。
- **"系统缺个 .claude"的别扭自解**:组合根**就是**工具想要的 project root,而它**自带**控制面,repo 子目录保持干净。

> 工具摩擦(唯一代价):git/Claude-Code 类工具默认 `cwd==repo 根`。让 agent 的 git 操作在 `repo/` 里发生(cwd 设 `repo/`,或 `-C repo`,或组合根当 project root 让工具向上找到 `.yoitsu`)。这是 assemble 时写一次的确定性逻辑,非运行期负担。

---

## 5. 单写者纪律(eventstore 与 git)

跨 eventstore 与 git 复用同一条纪律:**系统侧是单元唯一对外写入者**。agent 产内容,**palimpsest 落 commit**(避免 git 并发 index lock,也避免靠 agent 自觉提交带来的不确定性);事件由 record-then-act 自带边盖章。

**共享板不需要单写者**:flush 是逐文件原子写、last-flush-wins(v1 §11.2/§11.6),文件级原子即可,并发兄弟 finalize 不会撕坏彼此——冲突覆盖是被认领的语义,不是竞态 bug。flush_seq 为全局单调原子计数(v1 §11.2)。

---

## 6. assemble / harvest 步骤(palimpsest)

**assemble**(启动 scriptio 前):

1. 开一个临时组合根(scratch,**非 git repo**)。
2. 挂 `repo/` worktree:新委派单元从 base ref;join 延续从**上次收割存的 commit**(父 repo 状态由此续上)。
3. 从 evo bundle 投影 `.yoitsu/`(本 role 的 role/prompt/tool/context),只读为主。
4. 共享板 cap setup(`SharedDirCapability`):从共享根(per-spawn-tree,v1 §11.1)快照本地 `shared/`;发 `file.ready` 事件(含 `snapshot_flush_seq`)。
5. 注入 context:新委派 = goal + 所授 credit;join 延续 = 额外把子 outcome(从事件日志重建)注入 `.yoitsu/`。
6. cwd = 组合根(工具 project root),git 操作指向 `repo/`,credit 预算与 shared_root 入进程 env。

**harvest**(scriptio 退出时):

1. 读该 scriptio 的终止事件(record-then-act,已落盘)。
2. git 面:**palimpsest** 把 `repo/` worktree 提交(单写者),commit ref 事件入 eventstore。
3. 共享板面**不在 harvest 里**:flush 已由 `SharedDirCapability.finalize` 在 scriptio 收尾时完成(逐文件 merge 到共享根,发 `file.flushed` 事件,**happen-before `completed` 事件**,v1 §11.2);palimpsest 只消费其事件。
4. 若 `.yoitsu` 被演化(少见)→ 写回 evo 存储。
5. 未用 amount 归还父的余量;若该父这一叉的子已**全部 terminal** → 启动父的下一个 scriptio(§2.3)。
6. 丢弃组合根。

> 异常终止(credit 花光 / provider 不可用 / 崩溃)的收割与 **WIP 闭环**见 §8,**本轮暂缓**。

---

## 7. 理论根 / 已否决的替代(决策记录)

- **WRC / 双 facet credit(2026-07-01 否决)**:Dijkstra 扩散计算、Dijkstra–Scholten、加权引用计数是**分布式**终止检测,前提是没有中心观察者。本系统有——palimpsest 亲手启动每个子进程、持其句柄,终止中心直接可见 → credit 塌回 amount 一个量(§2.1),终止判定见 v1 §11.4。
- **Contract Net / 认领市场(不用)**:认领无主语,见 §0。
- **独立 blob CAS(已删,ADR-0015)**:见 §3。
- **LLM 时代 done 是退回未解决的真问题**:AutoGPT/BabyAGI 不自终止(反例);可跑系统都把 done 交外部权威——AutoGen(termination condition)、LangGraph(END sink)、Anthropic multi-agent research(orchestrator 决定够不够)、DyLAN(评分剪枝 + early-stop ≈ 我们的判官)。
- **拓扑研究 baseline**:MacNet/DyLAN(chain/tree/graph 拓扑对协作的影响),对应"DAG 收不收敛"。
- 这些 LLM 侧具体机制凭记忆给框架,**精确引文待核**(可后续跑 deep-research)。

---

## 8. 开放问题(本轮暂缓,待用户再想)

- **WIP 闭环**:scriptio 有两种终止——`completed` 与**未完成**(credit 花光 / provider 不可用 / 崩溃 / 硬迭代上限)。未完成态需捕获成 WIP,但 **WIP 现在是只进不出的 sink,会越积越多**。已讨论的方向(未拍板):typed reason 显式化、"WIP=未归还委派句柄"让终止不变量在树边界强制处置、轮末默认写销+按 run 归档、deadline/超时兜底、resume=join 延续的同一操作。**用户要再想,先不实现。**
