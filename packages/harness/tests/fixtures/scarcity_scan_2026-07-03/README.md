# 稀缺旋钮扫描(2026-07-03,8 轮真机,账面 $0.293 / 钱包 $0.067)

问题:找 B*(root budget)使"独狼不可解、分解付得起、压缩有利可图"。
旋钮重标定(对齐真实价格):min_cost 0.05→0.005、spawn_cost 0.01→0.001,
HARNESS_ROOT_BUDGET 旋钮化,run_meta 记三旋钮 + 缓存分账。

## 结果:B ∈ {0.05,0.04,0.03,0.02} × 2,**B* 不存在(合法 null)**

- 独狼在 B=$0.02 仍 solved(partial/budget_exhausted 下 endgame 保留输出能力,
  读完即可从 context 出答案——gate 掐的是后续迭代,不是已读进上下文的知识)。
- flash 150 篇钱包真价 ≈ $0.006/轮,缓存命中 ~93%(区间 85–97%),
  钱包 ≈ 账面 23%。budget 在此规模造不出稀缺。
- run-38(B=0.03)独狼一次失败,同臂 run-39 成功——噪声非系统性。

## run-37 = 首批 cost gate 实弹记录(events 全档 gz)

B=0.04 分解轮(8 jobs/depth 2):cymso 被硬杀(budget_exhausted/cost)、
clohp/两个重入走 endgame 体面收尾、root-r1($0.0352)聚合,solved。
clamp 自查表与实际接受/拒绝完全吻合(k=4 过、孙 k=5 被 affordability 拒)。
无 shared/ 落地(reentrant root 从 summary 独狼式聚合)。

## known slack(记录,未修)

child 实际 cost 可微超 clamp 份额(gate fire 前最后一次 LLM call 不可分割,
cymso $0.00707 vs 份额 $0.0065)——留 Phase 2 收紧。

## 结论 → 下一步

**n_docs=150 的任务对 flash 太便宜,budget 无法造稀缺;稀缺必须来自任务侧。**
下一步:扩 distractor 池(v1-next-plan §6 放量前置)+ n_docs {300,600} 独狼
成本曲线探针(验 §3 超线性),再据曲线选 (n_docs*, B*) 定 P4 臂。
