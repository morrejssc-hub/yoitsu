# B 阶梯重入病灶取证报告(2026-07-04)

seed=11 / coupling_factor=2 / n_docs=600 / forensic 任务

分析器:`packages/harness/harness/reentry_forensics.py`
数据源:`/tmp/yoitsu-forensic/seed11-cf2-n600/run-{03,05,06,07}/events.jsonl`
(持久化 gz 存 fixtures/run-{03,05,06,07}/ 及 fixtures/pre_fix/)

---

## 1. 四轮 × 三病灶矩阵

| run | B     | 实花    | 写手落地 | P-blind | P-redig_covered | P-redig_lineage | P-megagoal | 核心死因 |
|-----|-------|---------|---------|---------|----------------|----------------|------------|---------|
| 03  | $0.12 | $0.128  | 0       | 2       | 0              | 7              | 0          | 写手层spawn_rejected(share<floor=0.002) |
| 05  | $0.20 | $0.251  | 0       | 4       | 0              | 20             | 12         | 活账后写手读完自己文档即破产 |
| 06  | $0.30 | $0.261  | 2*      | 0       | 0              | 6              | 4          | 写手工作区corpus/为空,batch内容null |
| 07  | $0.40 | $0.325  | 10      | 2       | 6              | 7              | 2          | root链每跳再委派;组装者仅剩$0.0037 |

*run-06两写手落地但batch内容为空("The corpus directory was empty"),共享板实际覆盖=0。

**结论:P-blind 和 P-redig_lineage 是四轮普遍模式,不是 run-07 特有。**
- P-blind(spawn前零shared/接触):run-03/05/07 均出现(run-06 无是因为该轮 root 自己先读 shared/)
- P-redig_lineage(重读已读文档):四轮全部出现,随 B 增大反而加重(run-05 最严重:20例)
- P-redig_covered(读board已覆盖的文档):仅 run-07 有(因为只有07轮board非空)
- P-megagoal:run-03 为0(预算太少,spawn直接被拒,goal层面无法构造);run-05/06/07均有

---

## 2. 重入跳表(root 链)

### run-07(B=0.40):root 链 5 跳

```
root                   $0.0026  list+read d001-d010 -> spawn(2 tasks)          P-blind
root-r1    B=$0.0994   $0.0048  list+read d001-d020 -> spawn(4 tasks,全corpus搜索)  P-blind+P-redig_lineage(10 docs)
root-r1-r1 B=$0.0236   $0.0090  list shared/(10 batches)+read corpus d001-d051 -> spawn("ALL d001-d600")  P-megagoal
root-r1-r1-r1  B=$0.0037 $0.0027 list+read d001-d010 -> spawn(2 tasks)  P-blind+spawn_rejected(share=$0.0004<floor)
root-r1-r1-r1-r1       $0.0039  read d001-d030 -> budget_exhausted      P-redig
```

root-r1-r1 是唯一读过 shared/(10 batches,d001-d100)的组装者。
读完 shared/ 后,它 spawn 了一个 goal="Read ALL files d001-d600"、budget=\$0.0167 的任务 —— 这是 **P-megagoal 的核心实例**:60 写手成本 \$0.41 >> share \$0.0167。

root-r1-r1-r1 被批 \$0.0037(spawn_cost=0.001×2+self_reserve),spawn 2 任务后立即被拒(child_share=\$0.0004<floor)。

### run-07:中层 ckftn 链

```
ckftn-cggda  -> ckftn-cggda-r1 (shared读13次,corpus 52 docs,budget_exhausted)
ckftn-cnlgx  -> ckftn-cnlgx-r1 (shared读11次,corpus 30 docs,budget_exhausted)
ckftn-cyqxk  -> ckftn-cyqxk-r1 (shared读10次,corpus 51 docs,budget_exhausted)
ckftn-r1                         (corpus 170 docs,P-blind,budget_exhausted)
```

ckftn 子树总花费 \$0.161,均烧在 ckftn 层级的二次搜索上,无一进入组装。

### run-03(B=0.12):root 链 3 跳

```
root         $0.0025   read d001-d010 -> spawn(2) 
root-r1  B=?  spawn_rejected 内层若干
root-r1-r1  B=?  最终 spawn_rejected(child_share=$0.0012<floor)
```

写手层 spawn 全被 share<floor 拒绝,0 写手落地。
P-blind=2(root-r1 和 root-r1-r1 均在 spawn 前未读 shared/)。

### run-05(B=0.20):root 链多跳

P-blind=4,P-redig_lineage=20 —— 活账修复后,每个 join 都有重入跳继续读大量 corpus 然后再委派,写手层成本耗尽。root-r1 读了 80 个 corpus doc 然后 spawn 全量搜索任务(P-megagoal),被拒后 r1-r1 同样。

### run-06(B=0.30):root 链 2 跳(不同模式)

root 本身先读 shared/(1次),然后 spawn 4 个并行搜索。root-r1(join)读 shared/ 后无 P-blind。
2 个写手落地但 corpus 工作区为空(infrastructure 问题),batch 内容 null,组装者 root-r1-r1 因此读共享板无收益,只能继续读 corpus,直至 budget_exhausted。

---

## 3. 覆盖可行性算术

### 价目基准
经济常数来自 run-07(唯一有真实写手落地的轮次):
- spawn_cost = \$0.001
- avg_writer_cost = \$0.005833(10 写手,各读 10 docs)
- per_doc_cost = \$0.000583(= 0.005833/10)
- 组装段(root-r1-r1 读 10 个 batch files)= \$0.008976

**命题:600 篇全覆盖需要 60 个写手×10 docs/writer**

```
60 writers × (spawn_cost=$0.001 + writer_cost=$0.005833)  = $0.4100
root dispatch (root + clohp orchestrator)                   = $0.0061
assembly (root-r1-r1 读 60 batch files,线性外推)           = $0.0090 × 6 = $0.054 (悲观) / $0.009 (乐观)
─────────────────────────────────────────────────────────────────────
最低需要(乐观组装): $0.4100 + $0.0061 + $0.009 = $0.425
最低需要(悲观组装): $0.4100 + $0.0061 + $0.054 = $0.470
```

| B    | vs 乐观 $0.425 | vs 悲观 $0.470 |
|------|--------------|--------------|
| 0.12 | 不可行 (-$0.305) | 不可行 (-$0.350) |
| 0.20 | 不可行 (-$0.225) | 不可行 (-$0.270) |
| 0.30 | 不可行 (-$0.125) | 不可行 (-$0.170) |
| 0.40 | 不可行 (-$0.025) | 不可行 (-$0.070) |

**结论:run-07 的 10-docs/writer 粒度下,全覆盖在任意测试 B 值下均不可行,即便 B=0.40 也差约 $0.025–0.07。**

备注:run-06 的 45-docs/writer 粒度下经济性好得多(per_doc_cost=$0.000239),但 run-06 的 corpus 工作区为空属于 infrastructure 故障,成本数据不可直接外推。若按 run-06 经济参数:
- 14 writers × $0.011740 = $0.164 + dispatch $0.006 + assembly $0.016 = $0.187
- B=0.20 可行(余量+$0.013),B=0.30/0.40 较宽裕

这提示:如果写手能批量读更多文档(45 vs 10),全覆盖经济性会大幅改善。当前 run-07 的 10-docs/writer 是组织者给出的粒度,不是物理下限。

### 实际浪费账(run-07)

总花费 $0.325:
- writer tier(clohp 子树)= $0.074
  - 10 writers 实际写 d001-d100 = **有效**
  - clohp 本身 = $0.0035(必要)
- ckftn 子树 = $0.161
  - ckftn 负责搜索 role keywords,但 board 已有结构化摘要;所有子任务最终 budget_exhausted —— **几乎全浪费**
  - 估计 P-redig 浪费: $0.16
- root 重入链 = $0.021
  - P-redig_covered 浪费(root-r1/r1-r1/r1-r1-r1/r1-r1-r1-r1 重读 board 已覆盖 d001-d100)= $0.021
- spawn_rejected 已消耗成本(cjkyc + r1-r1-r1)= $0.013

**可量化浪费: ~$0.034(P-redig_covered/spawn_rej) + ~$0.16(ckftn 无效搜索) ≈ $0.19,占总花费 $0.325 的 ~58%**

---

## 4. needle 位置核查(关键)

### 4 题证据文档(seed=11, cf=2, n_docs=600)

```
q1: Which place was the navigator at during t10?
  hop-1: d389  "The navigator is oscar."
  hop-2: d388  "oscar was at zaragoza at t10."  (q1/q2 共享 hub)
  answer: zaragoza

q2: Which place was the technician at during t10?
  hop-1: d256  "The technician is oscar."
  hop-2: d388  "oscar was at zaragoza at t10."  (共享 hub,同 q1)
  answer: zaragoza

q3: Which place was the validator at during t03?
  hop-1: d551  "The validator is rashida."
  hop-2: d231  "rashida was at quelimane at t03."  (q3/q4 共享 hub)
  answer: quelimane

q4: Which place was the surveyor at during t03?
  hop-1: d502  "The surveyor is rashida."
  hop-2: d231  "rashida was at quelimane at t03."  (共享 hub,同 q3)
  answer: quelimane
```

### run-07 shared/ 板覆盖范围

board_docs = d001–d100(10 个 batch 文件,每个 10 docs)

### 证据 vs 板覆盖交集

| 题 | hop-1 doc | hop-2 doc | hop-1 在板上? | hop-2 在板上? |
|----|-----------|-----------|-------------|-------------|
| q1 | d389      | d388      | NO          | NO          |
| q2 | d256      | d388      | NO          | NO          |
| q3 | d551      | d231      | NO          | NO          |
| q4 | d502      | d231      | NO          | NO          |

**所有 8 个 needle docs(d231, d256, d388, d389, d502, d551)均不在 d001–d100 的板覆盖范围内。**

### 结论:root-r1-r1 的"拒绝组装"是正确决策,不是致命错误

root-r1-r1 读完 10 个 batch 后 spawn "Read ALL d001–d600" ——  这是理性的:它已确认 d001–d100 板上无证据,需要更多覆盖才能组装。被它强行 spawn 的"全量搜索"因 P-megagoal(share=$0.017 < 估算 $0.389)被拒。

**真正的致命错误是:root 链在每一跳都再次发起"委派更多搜索"而非"用现有不完整证据组装并报告partial结果"。root-r1-r1 理解到 board 不够用——但它的唯一策略是 spawn 更大任务;没有"止损出局报告 partial"的行为模式。**

---

## 5. 行为跳诊断:最值得跨轮反馈的节点

**run-07 root-r1-r1 是最该被跨轮反馈诱导的行为跳。**

理由:
1. 它是四轮里唯一真正做到"读完 shared/ → 发现覆盖不足 → 决策"的跳
2. 它的选择是"spawn ALL"(P-megagoal,被拒) 而非"用现有结果报告"或"commit to partial answer"
3. 如果跨轮反馈告诉下一轮:"上轮 root-r1-r1 在此处有 shared/ 证据(d001-d100)但无法覆盖 needle,它 spawn 了一个不可负担的全量任务被拒,组装从未运行" —— 这直接指向"你应该用 partial 覆盖的证据先交付,而不是等待完美覆盖"这个行为变化

次优候选:root-r1(P-blind —— 它在有 shared/ 板的情况下不先读板,直接 spawn 全量搜索)。这是 run-03/05/07 反复出现的普遍病灶。

---

## 6. Unknowns 与意外

1. **run-06 corpus 工作区为空**:2 个写手找不到 corpus/,写了内容为空的 batch。这是 infrastructure/workspace setup 问题,不是行为模式。run-06 的 board_docs=0 不代表写手"写了但内容错",而是根本没有数据可写。run-06 的经济常数(per_doc_cost=$0.000239)来自这 2 个失败写手,**不可信**。

2. **P-megagoal unknown 案例(run-06)**:root-r1 的 goal "Read ALL documents from d001.txt to d150.txt" 用 ALL 关键字但无数字,分析器标为 unknown。实际是 150 docs × per_doc_cost,明确可解析但我们的正则未覆盖这种模式。后续可改进。

3. **ckftn 子树行为**:run-07 的 ckftn 子树花了 \$0.161 做 keyword 搜索(navigator/technician/validator/surveyor),但这是与 clohp(写手层)并行的另一条路径,最终全部 budget_exhausted。ckftn 没有写 shared/,属于完全浪费。这是 root 在初始 spawn 时派出两条并行路径(搜索+写摘要)的行为,造成预算分叉。

4. **run-05 的 "all 46 jobs have -rN"**:run-05 有 46 个 job,22 个是真重入跳(含 -rN 结尾),另外 24 个是非重入原始 job。0 个写手落地的原因是活账修复后所有写手的 child_share 在读文档过程中触碰 budget floor。

---

## 附:文件清单补充

```
fixtures/b_ladder_conserved_2026-07-04/
  run-03/events.jsonl.gz          (B=0.12,守恒经济,0 写手)
  run-05/events.jsonl.gz          (B=0.20,活账修复后,0 写手)
  run-06/events.jsonl.gz          (B=0.30,2 写手但 corpus 工作区为空)
  run-07/events.jsonl.gz          (B=0.40,10 写手,最佳约定标本)
  pre_fix/
    run-01_events.jsonl.gz        (修复前泄漏轮,仅对照)
    run-02_events.jsonl.gz        (修复前泄漏轮,仅对照)
    run-04_events.jsonl.gz        (修复前泄漏轮,B=0.20 overcommit 养出7写手,仅对照)
  reentry_forensics.md            (本报告)
```
