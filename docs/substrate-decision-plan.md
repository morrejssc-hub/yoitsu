# 衬底决策计划 v2 —— 文件统一接口 + 目录板(2026-07-02 收敛)

> **决策 + 实施计划**,非 as-built。收敛于 2026-07-02:真机标定(DeepSeek `deepseek-v4-flash`)暴露一串被 mock 掩盖的缺陷,叠加三轮 `fable` 独立评审后定稿。
> 本文**取代** `experiment-v1-emergent-memoization.md §11.2` 中"版本化 KV 后端 / `kv_*` 专用工具"部分,及 `palimpsest-architecture.md §3/§4` 的 KV 存储抽象描述(见 §6 被取代清单)。名词/经济学/终态两轴/mechanism-not-policy 原则仍以那两篇为准。

## 0. 一句话

把 KV **存储抽象**整个删掉:**板 = 一个共享目录,后端 = 文件系统,写历史 = 事件日志**。agent 世界接口收敛到 **{文件读 / 写 / 列 + spawn}**;三衬底(`repo/` `shared/` `.yoitsu/`)**按 role 挂载**;**prompt 只讲机制、文件承载内容**。

---

## 1. 决策清单

### D1 —— 统一文件操作替代专用 KV 工具
agent 用通用 `文件读/写/列` 访问板,删 `kv_get/kv_put/kv_list`。键 = 文件路径(允许 `/` 作子目录),寻址约定(§6③,主因变量)= agents 收敛出的路径/命名方案。
**理由**:专用 `kv_*` 工具本身是 policy nudge("这有专门共享工具,该用");普通共享目录 + 文件操作更中立,"要不要拿它 memoize"更纯粹留给涌现。测量(§8)与量化(§11.3)都不依赖工具形态,见 D2。

### D2 —— 删 KV 存储抽象,板 = 目录、历史 = 事件日志(**替代,非模拟**)
删除 `VersionedLocalFsKvBackend`、`LocalFsKvBackend`、sha256 键哈希、版本 sidecar 整套。共享盘只存**当前态**(逐文件 last-flush-wins,覆盖即覆盖)。**全部写历史活在 append-only 事件日志**(每次 finalize 的 `kv.flushed` 写清单)。
**理由**(fable 严格验证):§8 每个量都能只靠 {事件日志写清单 + 读清单} 重建;版本化后端唯一在护的"覆盖不毁史料"已被 flush 事件覆盖——sidecar 是同一份历史的冗余第二副本。崩溃恢复、run 产物留存、任意历史态回放全部等价迁移到事件日志(§11.3 本就规定事件日志是观测侧真相)。
**代价**:见 §2 三处事件负载修复(必做,否则测量缺料)。

### D3 —— 三衬底,按 role 挂载(不是路径围栏)
| 衬底 | 目录 | 对象 agent | 语义(cap 管,对 agent 隐形) |
|---|---|---|---|
| 任务 | `repo/` | 挂载 | 语料(读)+ deliverable(写);git-continuant(垂直续传, §11.8) |
| 协调板 | `shared/`(暂定名) | 挂载 | 每 scriptio 本地快照;finalize merge-flush 回共享;§11.3 量化 |
| evo | `.yoitsu/` | **不挂载** | 全套 role / role prompt / cap fn / context fn 定义;仅 meta 读写 |
**理由**:对象 agent **根本没挂 `.yoitsu/`**,"对 evo 只读"(§7)靠"不存在"强制,比访问控制工具强、且免掉过度设计的路径前缀围栏。

### D4 —— prompt = 机制,文件 = 内容(分工,非取舍)
prompt 只介绍**机制**:有哪几个目录各是什么、文件怎么操作、"你对 `shared/` 的写在你回合结束后才对别人可见"。**内容**全在文件:`repo/` 语料、`shared/` 板、`.yoitsu/` 里所有 role/prompt/cap-fn/context-fn 代码。evo = 把 scriptio 掏空后那一整套可演化定义,量大且是代码,**塞不进 prompt,只能是文件**;对象 scriptio 拿到的是 context fn assemble 出来的**文本**,不碰 `.yoitsu/` 文件本身。

### D5 —— mechanism-not-policy 线 = 授权线
- **GLOBAL 前言**:我们写、冻结、严格中立机制(目录语义、文件操作、flush 可见性规则)。**永不出现 use-framing**(不能有"列一下板看有没有现成结果"这类——那就 author 了 stigmergic 查找)。
- **`.yoitsu` / evo 层**:evo 写,control 冻结 / treatment 演化,**可**携带被提拔的约定。对象 agent 只经注入文本读到,meta 读写。
- 对象 agent 读到 evo 提拔的约定 = **treatment 机制本身(§8 跨轮结晶)**,不是我们 author policy。"我们 vs evo"的作者身份线 = mechanism-not-policy 线。

### D6 —— spawn 保持专用控制工具,且是 scriptio-terminal
spawn 不文件化(文件=状态,spawn=控制;文件化会重引入轮询/mid-run 可见性,并破坏 "KV flush happen-before `agent.job.completed`" 定序)。**spawn 一发即结束当前 scriptio**(§11.3 BSP 一步=一 scriptio;§11.4 父跑完退出→子全 terminal→重入续)。已实现。

### D7 —— 单一 role,role 继承不由 agent 选(§2.5)
spawn 不暴露 `role`;子 job **继承父 role**。无限递归由 amount 兜(非"禁止 spawn 自己")。已实现(schema 瘦身 + `SpawnTaskData.role` 可选继承)。

### D8 —— deliverable 随 summary 上抛,root 写最终文件
非 root 的结果经**完成 summary**(§11.8 子→父通道 = context fn 投影)逐层上抛聚合;只有 root 写最终 `answers.json`。**修复** round-5 深树聚合失败(prompt 让所有人写 answers.json 是错的,非 root 那份没人读)。

### D9 —— credit clamp 是必需且当前松脱(标定发现)
`amount` 未真正门控 spawn → round-5 对 3 问任务炸出 **57 job、深度 7、~1.6 元、无产出**。需要:spawn 扣 amount、预算沿子树分、**叶子 amount 地板**逼"太小就直接算别 spawn"。§11.7 / §4.3 的旋钮,是任何可测轮次的前置。

---

## 2. 三处必做的事件负载修复(删后端前)

1. **写清单带值**:`kv.flushed` 现只记 `{key, flush_seq}`;须加 `value`(小值内联,或 `value_sha256` + ADR-0015 侧存 blob)。否则 §8 的 GT 机配(H(key|子问题)、board-mode、非 memo 类)无从算起——**唯一真缺口**。
2. **`kv.ready` 加 `snapshot_flush_seq`**:reader 建快照时可见的最高 flush 序号;跨写者命中归因(读命中的值是不是别的 scriptio 写的)靠它无歧义重建。
3. **`flush_seq` 改全局单调**:fable 查出 M1 既有 bug——计数器落在 per-job `ctx.resources`,两个并发 scriptio 都产 `flush_seq=1`,观测定序作废。移到共享盘上的原子计数(lockfile / 原子递增文件)。新旧方案都受影响,必修。

---

## 3. 承重不变量(不可退让)

- **§11.3 flush 量化**:`shared/` 是每 scriptio 本地快照,finalize 才合并;兄弟只在写者 scriptio 结束后可见。cap/挂载行为,与"删存储抽象"无关,保留。
- **happen-before**:KV flush 及其事件必须 happen-before `agent.job.completed`(§11.2)。
- **control seed 审计**:`.yoitsu/` seed(role prompt + context fn)须冻结成**可 diff 的仪器产物**,context fn 只注入 goal + credit、**零板 framing**。两臂对比的干净度全押在此。
- **授权链零人工编辑**:grievance→proposal→`.yoitsu/` 端到端 LLM 生成,任何人工润色都污染"我们 vs evo"线。
- **§11.6 claim-only**:值 = 不透明文件字节;writer_id/flush_seq 仅在事件日志(观测侧),永不给 agent。

---

## 4. 实施分期

- **Phase 0 —— 文档收口**:把本决策写进 canonical(重写 `experiment-v1 §11.2` 与架构 §3/§4 存储层),标注被取代项。*(本文件即 Phase 0 的决策底稿。)*
- **Phase 1 —— credit clamp(最急、最小、正交)**:spawn 扣 amount + 预算沿子树分 + 叶子地板;解掉 round-5 爆炸,让轮次可测。
- **Phase 2 —— 衬底重构**:删 `kv_backend.py` 两个后端 → `shared/` 目录 + 文件操作;§2 三处事件修复;按 role 挂载;语料进 `repo/` 文件(corpus Path 2);deliverable 走 summary。
- **Phase 3 —— prompt 分层 + context fn 从 role 定义拆出**(treatment 才能演化它);GLOBAL 中立前言按 D4/D5 落地。

标定(C)在 Phase 1 后随时可跑真机验证收敛与每轮成本;D(control 真跑)与用户共同决定 N。

---

## 5. 标定发现 & 环境事实

- **真 LLM = DeepSeek 官方**(key 在 `/root/.config/yoitsu/llm.env`,gitignored,repo 外,**切勿提交**)。余额 ¥86.89。模型 `deepseek-v4-flash` / `deepseek-v4-pro`,均 reasoning 模型(发 reasoning_tokens),function-calling 可用;flash/pro 两档 = §8 双模型 null 归因轴(免本地 GPU)。
- **钱不是瓶颈,wall-clock 是**:单 job ~0.003–0.14 元;每 job 一个子进程 + reasoning 慢,深树一轮可达十几分钟。
- round-5:57 job / 深度 7 / ~1.6 元 / 无产出 → 两个病根:**过度分解(D9)** + **深树聚合断裂(D8)**。
- mock 一路把真机缺陷脚本绕过(瞎编 role、spawn 不停、死工具),每个都成了一处机制级修复。

---

## 6. 被取代的旧决策(相对 v1 §11 / 架构 §3–4)

- 版本化 KV 后端(on-disk 版本 sidecar)——历史移入事件日志(D2)。
- `kv_get/kv_put/kv_list` 作为协调 affordance——改统一文件操作(D1)。
- sha256(key) 文件名 + `{"k":...}` header——键即路径,后端即文件系统(D2)。
- "workspace 本地 kv/ 缓存"措辞——`shared/` 本地快照,存储不在 agent 可导航工作区(D3)。
- 保留:per-spawn-tree 共享 scope(§11.1)、buffer-and-flush 量化(§11.2/§11.3)、claim-only(§11.6)、通道清单/三节奏(§11.8)。

---

## 7. 待用户拍板

- **目录名**:`shared/`(推荐,最中立)vs `board/`。**暂定 `shared/`**,Phase 2 前可改。
- **分期顺序**:推荐 0→1→2→3(credit clamp 先)。
- 其余(corpus Path 2、deliverable-via-summary、role 继承、spawn-terminal)已在上文定案。
