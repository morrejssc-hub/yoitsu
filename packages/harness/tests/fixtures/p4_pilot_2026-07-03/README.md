# P4 pilot(2026-07-03,3 完整轮 + 1 中止轮,账面 ~$1.8 / 钱包 ~$0.65)

regime:n_docs=600(v2)、B=0.06、floor 0.005、ceiling 8M、timeout 3600s。
round 4(seed12/cf2)因全天累计花费越过用户预算线被人工中止(约 60% 进度),
其 meta 存为 _PARTIAL,数字不作判读依据。

## 过闸判读:FAIL(预注册判据)

| 轮 | cf | 分类 | 树 | 落地 | 备注 |
|---|---|------|-----|------|------|
| seed11 | 0 | decompose_but_fail:spawn_rejected | 24/d4 | 0 | 9 拒,写手层全灭 |
| seed12 | 0 | decompose_but_fail:spawn_rejected | 135/d20 | 0 | 55 拒,thrash,撞 8M ceiling,$0.65 |
| seed11 | 2 | decompose_but_fail:budget | 126/d21 | **7 写 + root 读回** | 45 拒,组装前预算切断 |

约定意图 3/3 强涌现(batchN 族,写手 8-42);落地被三重挤压杀死。

## 诊断(算术已核)

每层 25% 储备税 → 叶子层可用 = B×0.75^depth;B=0.06/depth2/50-80 叶
→ $0.0004-0.0007/叶,而模型自然批次(30 篇/叶)真实成本 ~$0.002-0.004,
floor 还要 0.005 —— 写手结构性饿死 + 重入→再派→再拒 churn(depth 20+)。

## 重启点(已算,待预算解锁验证)

B ∈ [0.10, 0.14](卡在高效树成本 ~$0.10 与独狼成本 $0.18 之间)、
floor 0.002(≈叶子真实成本)、可考虑 respawn 护栏收紧防 thrash。
先 B-阶梯 2-4 轮(钱包 ~¥3)再放量。
