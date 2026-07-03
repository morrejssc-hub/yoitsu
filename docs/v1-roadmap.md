> **STATUS: 已作废 / 已融入正典(2026-07-03)。** §1 修复全部落地、§2 标定跑出首个真信号,结论折入 `experiment-v1-emergent-memoization.md` §11.9;前向计划见 `v1-next-plan.md`。本文留作日期化存档,勿据此行动。

# v1 前向计划(2026-07-02)

> 高层路线,不入实现细节。目标设计见 `experiment-v1-emergent-memoization.md` + `palimpsest-architecture.md`(衬底决策已并入其 §11 / §3–4);迁移状态见 `README.md`。本文只答"接下来做什么、为什么、什么顺序"。

## 0. 现状一句话

**衬底完成、法证 agent-round 真机端到端跑通。** 单一 role + spawn + 可重入父 + 共享板(`shared/` 目录 + 统一文件工具)+ credit clamp 全落地;§4.4 法证任务用真 LLM 跑通(agent 从 `repo/corpus/` 读语料、答对、写合法 deliverable、走 repo/ 收割 + token-subset 打分)。测量流水线(§8)就位。**下一步 = 把它推进到能产出实验信号的规模,并补齐 scale up 的安全网。**

## 1. 近期修复(scale up 前,fable review 2026-07-02)

按优先级,均有界:

1. **负 child_share(correctness)**:`distributable = B·(1−ρ) − sc·k` 可为负,local 路 floor=0 时负值悄悄过地板 → 子 job 负预算。**无条件 `distributable ≤ 0 拒绝 spawn`**(父付不起)。
2. **local 路接 role_reader**:现 `role_reader=None` → 叶子地板恒 0 → 分解不被硬夹。DeepSeek 便宜、`max_total_cost` 几乎不触发,树深实际只由地板挡。接上让 `min_cost` 地板生效 = round-5 爆炸的安全网。
3. **`list_files` 改递归**:现只列顶层,首查看不到嵌套 → **隐性偏袒扁平键、压制层级键涌现**。寻址约定是主因变量,这个偏置必须消除(或显式记为有意的深度-1 约束)。倾向递归 = 最中立。

## 2. 标定(第一个真信号)

修完 §1 后跑标定,目的是确认实验落在正确 regime——**agent 会不会在有压力时自发分解 + 记忆化**。

- **规模**:标定档 `n_q=4, n_docs=60, coupling_factor=1`(问题间共享子事实 = 记忆化机会);真测量档 `n_docs≈150–200`(§3 上下文退化超线性,制造分解压力)标定确认成本后再上。
- **看三件事**:① agent 是否真分解(spawn 树规模、深度);② 树是否被 credit clamp 夹住(不爆炸);③ 有没有自发在 `shared/` 上记忆化(寻址约定的雏形)。
- **对照(fable 建议)**:同批跑 `coupling=0` vs `1`——若 agent 在 1 记忆化 hub fact、0 不记,是"任务结构无 evo 即可感知"的强信号;若两臂都忽略,evo 杠杆更大。翻倍标定成本换早期判断。
- **产出**:每轮成本 / wall-clock / 树规模的经验先验 → control 臂 N 由此定。

## 3. 通向 M2 control / M3 treatment

- **M2 control 臂**:标定确认 regime 后,跑 N 轮独立(冻 evo + context fn),测寻址约定的轮内形成度(H(key|子问题) 等 §8 指标)。N 与预算由标定成本决定,与用户共同拍。
- **M3 treatment 臂**:引入 `.yoitsu/` evo 存储(role/prompt/cap-fn/context-fn 定义)、meta 层、grievance 通道(机制未设计,M3 前补)、validation 闸、context fn sandbox。**两臂之差 = 跨轮结晶**(evo 提拔约定,开局即带上一轮)。`RoleMetadata.mounts`(按 role 挂载、对象 agent 不挂 evo)在此阶段随 `.yoitsu/` 一起引入(此前推迟,不为不存在的东西空建围栏)。

## 4. 已知技术债(不阻塞,记录)

- **endgame 回合**:`_ENDGAME_BLOCKED_TOOLS` 死代码(分支恒在工具循环前 return);`max_iterations_hard` 遇 endgame 同触时软一格;`endgame_reserve_fraction` 无上界校验。M3 硬化前收。
- **打分**:token-subset 匹配对 1–2 元 canonical 有 over-credit 风险(当前 3 元组不触发);空链 → `citation_validity=1.0` 虚高(报告时按空链排除,或加 `chain_submitted` 标志)。
- **repo/ 续传**:local 轻路无 git clone,`repo/` 是每 job 临时 cwd + 每 job 现拷语料;真 git-continuant(D3 §11.8 垂直续传)未接——当前实验不需要(语料只读、deliverable 走 repo/ 收割),但引入需持久 repo 状态的任务前要补。

## 5. 工作方式

workflow / subagent 分工:opus 计划 + review,sonnet / haiku 做有界机械件,fable 终审。**实现相位拆细粒度、每步带 gate,不让单 agent 长跑。** 花钱的真机轮次先小案子、限额兜底,标定数字出来再放大。
