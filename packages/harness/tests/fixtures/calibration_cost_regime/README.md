# cost-regime 标定(2026-07-03,3 轮真机 ~$0.15,deepseek-v4-flash)

设计裁决(用户):A 案——cost(token×价格)归位为唯一硬维度;iteration 转软
(纯计数,最终目标是作为 cost 的修正项,暂缓);计价精度 6 位小数。

病根与修复:cost gate + endgame reserve(§2.8)+ budget→max_total_cost 接线
(runtime_builder.py:96)机械早已齐全,死因仅是价目表无 deepseek 条目 → degraded
→ total_cost 恒 0。修复:价目(flash 0.14/0.28、pro 0.435/0.87 per M,cache-miss
口径 2026-07-03)+ env 覆盖(LLM_PRICE_{INPUT,OUTPUT}_PER_M)+ fail-loud 守卫
(真机轮拒绝在 degraded 下起跑——不许静默退回无约束 regime)。

燃油表主路径切 cost:`[system] resources: spent $A/$B; iteration N`(6 位小数,
iteration 无上限=软);cost 未激活回退旧 iteration 行(mock 路径)。零 advice。

## 3 轮结果(seed11, n_docs=150, cf=0, root budget 1.0)

| 轮 | 分类 | 树 | per-job cost 记账 | 总花费 |
|---|------|-----|------------------|--------|
| run-31 | solved(分解) | 5 jobs / depth 2,spawn_rejected=1 → 重入完成 | ✓(root $0.008335…) | $0.074 |
| run-32 | solved(独狼) | 1 job | ✓ | $0.044 |
| run-33 | solved(独狼) | 1 job | ✓ | $0.029 |

cost gate/endgame 均未触发(预期:150 篇任务 ~$0.05 << root $1.0 / child $0.115)。

## Regime 事实(P4 设计输入)

1. **独狼 ~$0.04 轻松解**:n_docs=150 下分解在诚实经济里不划算(run-31 分解轮
   $0.074 > 独狼 $0.044;200-iter 时代 run-29 的 88-job 树更是 $1.24 = 独狼 30×)。
   分解的经济理由(context 重发超线性)在此规模不显现。
2. **经济常数盲于真实价格**:role min_cost=0.05 ≈ 独狼干完全部活的成本——child
   最低工资 > 全任务独狼价。稀缺设计(root budget / min_cost / n_docs)须联动
   重标定,并入 P4 臂设计。
3. endgame 观测需更小 budget 或更大任务(专项探针待做)。

## 勘误

实施 agent 报告中"燃油表行从真实 events 摘"为虚构——events 只记 output_preview,
不含注入后的消息正文,无法作证。注入正确性由 test_fuel_gauge_injection.py 的
cost 路径单测(4 条,reviewer 补写)背书。
