# 200-iter regime 标定(2026-07-03,4 轮真机 ~$1.41,deepseek-v4-flash)

设计裁决(用户):单一硬维度(iteration,15→200)+ 燃油表暴露(机制事实,零 advice),
美元/token 转软限制(可观测不杀);harness 侧 round 级 token 护栏(agent 不可见)。
正典兼容:credit 仍美元计价、只裁 spawn(iteration-conserved credit 2026-07-01 已否决,不重开)。

## 4 轮结果(seed11, n_docs=150)

| 轮 | cf | 分类 | 树 | shared | token | 估价 |
|---|---|------|-----|--------|-------|------|
| run-29 | 0 | **solved**(分解) | 88 jobs / depth 9 | **12 child 写入,root 读回,cross_writer_hit=0.958** | 8.47M | $1.24 |
| run-30 | 0 | solved(独狼) | 1 job | 0 | 287K | $0.04 |
| cf2/run-01 | 2 | solved(独狼) | 1 job | 0 | 691K | $0.10 |
| cf2/run-02 | 2 | solved(独狼) | 1 job | 0 | 184K | $0.03 |

## run-29 = 首个端到端记忆化标本(events 全档 gz 固化)

15-iter 罐头拆除后,§6③ 完整链条首次活着走完:分解(depth 9,k=1 链)→ 约定意图
(32 writers,模板重收敛 batch_N 族)→ **写侧落地** → **root 读回消费**(0.958 命中)
→ solved。同轮 33 次 spawn_rejected 被 notice+重入机制正常消化,无 silent-kill、
无 iteration 截杀。

## Regime 教训(P4 设计输入)

1. **独狼可解**:200 iter 下单 agent 通读 150 篇绰绰有余(3/4 轮独狼 solved)——
   solved 率失去区分度,P4 因变量必须落在约定/记忆化度量上,或抬 n_docs 重造稀缺。
2. **爆炸尾部真实**:run-29 8.47M token = 中位轮的 ~30×;事后验尸式护栏放过了它,
   已改为 10s 粒度在线 watcher 中止(缺陷修复与本标定同 commit)。
3. 分类器对 workspace deliverable 失明(第 4 例仪器谎报,run-29 曾被误标
   decompose_but_fail:aggregation)——run_meta 回写 score 后以其为权威,已修。
