# Replay payoff 探针记录(2026-07-03,三轮,18 真机 run,共 ~$0.30)

问题:silent-kill 修复后,被拒 child 重入能否把已声明的 `shared/batchN` 约定真正落地?
刺激:fixture `forensic_seed11_convention_budgetkilled` 的两个 child(cymso/c26en),
重入 goal 走真实构造路径(`expand()` 真算 reason + `_build_spawn_rejected_notice`),
budget=0.115(原轮 clamped share),n_docs=150,空 shared_root,deepseek-v4-flash。

## 三轮刺激演进

| 轮 | 刺激 | 结果 |
|----|------|------|
| run1 | 裸 notice(被拒 task goals 被机制丢弃——发现机制缺口) | 0/6 primary |
| p2b | notice 事实补全(reason 数字 + goals 逐字),但含 policy 泄漏 `"solve directly"` | 0/6 primary |
| p3  | 净化刺激(spawn_handler reason 剥掉全部 advice) | 0/6 primary,respawn 0/6 |

## ⚠️ 编码器勘误(仪器撒谎第 3 例)

`probe_summary_run1.json` 与 `probe_summary_p2b.json` 由**旧编码器**写出,其
`secondary: answered_directly_no_shared` 与 `completed: true` 是错的。修正编码器
(以终态 gate)重判:**12 轮中 10 轮真实终态是 `partial/budget_exhausted/
max_iterations_hard`(iteration_killed_reading,15/15 打死在逐篇碾读上)**;仅 run1
的 cymso-rep2(1 read 异常轮,标本 `events_run1_cymso_rep02.jsonl`)与 cymso-rep3
是干净完成。`probe_summary_p3.json` 由修正编码器写出,可信。

## 结论(预注册矩阵:0/6 → 净化后 informative null)

轮内 payoff 在该 regime 下**结构性死亡**,三重锁:
1. 直接解不可能:150 篇 ÷ 15 iter 硬顶(~10 read/iter,读完即死,无 iter 可写);
2. k≥2 再派被 floor 拒(child_share 0.0072–0.033 < 0.05);
3. k=1 其实付得起(0.076 > 0.05,spawn_cost 项所致)但**从 notice 数字不可推出**
   (模型不知 rho/spawn_cost/自身 budget;naive 推算 5×0.0072=0.036<0.05 → 结论
   "任何 k 都不行")——advice 剥除前后 respawn 均 0/6,证明抑制不是措辞而是可推知性。

含义:§0 的"约定偶尔落地"= 该轮 budget/iteration regime 恰好容得下原始 k-spawn;
iteration 硬顶(per-job 平坦、与 dollar budget 脱钩)是真实稀缺资源,spawn 是买
iteration 的唯一途径,而 credit clamp 以美元计价——货币错配,P4 设计须直面。
