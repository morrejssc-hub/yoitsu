# M3 探针 + 预算经济修复:findings 全记录(2026-07-04 → 07-05,已结题)

> 承接 `v1-next-plan.md` §0。记录一个完整的"发现伪象 → 深切衬底 → 干净重测"弧:
> refund pilot 的 solve 是泄漏伪象(§1)→ 账本 + settle-join 两刀重铸经济(§2.1)
> → 配对 6 轮干净重测(§2.5)。**终态结论:正确记账单独使 1/3 seed 真实可解
> (seed17,无注入);泄漏时代全部 solve 归因泄漏;跨轮机制事实注入稳定消减
> 派发病灶(失败下移一档)但不翻转 solve。** 本文档为归档记录;活计划在
> `v1-next-plan.md`。

## 1. 三个发现(一真、一伪象、一被污染)

### 1.1 【真】needle 翻案:拒绝组装是理性的
B 阶梯原结论"root 不肯提前组装 = 行为层天花板"**错了**。`reentry_forensics` 核查
seed11/cf2/n600 的 4 题证据链 doc(d231/d256/d388/d389/d502/d551)**全部落在 run-07
板覆盖 d001–d100 之外**——root 读完板发现证据不在、继续要求覆盖,是**正确决策**。
真病灶是四轮普遍的:P-blind(spawn 前不读板)、P-redig(重挖已写 doc)、P-megagoal
(批的 share 不够 goal 要求的读取量)、死胡同子树(run-07 ckftn 烧半个预算零产出)。
**这一条独立于 refund bug,仍然成立。**

### 1.2 【伪象】refund 实现 re-开了预算泄漏
组装饿死的**诊断**是对的:重入 lineage 守恒扣 `shares_granted`,child 花剩份额不退,
组装者钱包几何衰减到 ε(seed17/round2 legacy 实证:root 授 $0.2979 但全树只花 $0.2675)。
**但补的药(`HARNESS_SHARE_REFUND`,按 `B − own − Σmin(已终结child子树实花, 份额)`
清算)本身漏了 inflight**:重入越深,越多子树尚未 settle,`settled_children_spend`
越小 → 退还越多 → root 钱包跨重入链几乎不缩。budget_lineage 铁证(seed23/round1_refund):

```
root-r1:       granted=0.2969   settled_spend=0.0906
root-r1-r1:    granted=0.2852   settled_spend=0.0095   ← 几乎不缩
root-r1-r1-r1: granted=0.2778   settled_spend=0.0024   ← 仍 ~0.28
```

后果:refund 轮机制口径(cache-miss)实花系统性超 B:

| round | nominal | ×B | ceiling_hit |
|-------|--------:|---:|:---:|
| seed23/round2_refund | $0.311 | 0.78× | — |
| seed17/round2_refund | $0.488 | 1.22× | — |
| seed17/round1_refund | $0.735 | 1.84× | — |
| seed23/round1_refund | $1.000 | **2.50×** | — |
| seed13/round2_refund | $1.186 | **2.96×** | **是** |

守恒测试(598 passed)之所以没抓到:`test_refund_on_inflight_child_not_refunded` 断言
`inflight_shares==0`,理由"join-all 不变式"——**该不变式在真重入运行时是假的**
(深层重入链未 settle 就已在花钱)。合成树测对了、真运行漏了。**谎报未遂第 9 例:
仪器(单测)背书了一个运行时不成立的不变式。**

### 1.3 【被污染】2×2 矩阵:solve 被超支买来
注入± × refund±,B=0.40/n_q4/n_docs600/cf2,seed{13,17,23}(11 轮,fixtures
`probe_m3_feedback_2026-07-04/`)。3 次 solve(chain_recall=1.0)全在 refund 开,
但 refund 开 = 预算不再硬:

- seed23/round1_refund(无注入)solved,但**花 2.5×B**——solve 被泄漏买来,
  "refund 单独即可解"这个关键判读**作废**。
- seed17/round2_refund(注入)solved,花 1.22×B。
- seed23/round2_refund(注入)solved,花 **0.78×B**(唯一未超 B 的 solve,33 jobs,
  病灶清零)——**这一个不被超支污染,是仅存的干净信号,但 n=1、是"二者齐"格。**
- 0/6 legacy(refund 关)轮解出。

**净判读**:"refund 必要、反馈救差规划者"这条因果链,被"refund 同时放开了预算"
彻底混淆——无法分清 solve 是"正确退还未花预算"还是"允许超支 2.5×"的功劳。

## 2. 前向计划(先修衬底,再谈因果)

守 `v1-next-plan.md` 八条纪律,尤其 #5 仪器可信先于测量、#2 解耦混淆。

1. **修 refund 使守恒真成立**(阻塞级,先做)——**✅ 已完成,且以更深的切法**:
   不修公式,改为**持久化预算账本**(`trenni/ledger.py`,BudgetLedger)。账户按
   task 血统,生命周期与 scriptio 解耦;钱只铸一次(open_root),此后只**转移**
   (spawn=transfer、spawn_cost=fee、completed=charge、join 时静默子树=reclaim)——
   守恒是构造出来的,inflight 子树的钱在子树自己的账上,parent 结构上花不到,
   "漏扣 inflight"这一类公式 bug 不再可能。重入预算=账户余额快照(非公式);
   spawn-rejected 重入扣 spent_cost 盖戳(顺带关闭原文档化 slack)。逐操作守恒
   断言(Σ余额+Σ实花+fees==B)+ journal 落事件流(`agent.job.ledger`,可 replay
   恢复/审计)。`HARNESS_SHARE_REFUND` 已删;`HARNESS_LEDGER_RECLAIM`(默认开)
   =0 时精确复现搁浅经济(对照臂)。守恒测试换成**真 inflight 场景**(孙代在飞时
   祖父 join → 断言不回收 + 全树守恒),取代旧合成树假不变式(inflight==0)。

   **补切(2026-07-05,settle-join)**:诊断出系统里有**两个不一致的"done"**——
   控制流的(child 首个 scriptio 完成即 join 可发)与钱的(子树静默才可回收),
   缝隙即 bug 温床(谎报第 9 例的病根、读半成品板=时序噪声进 DV、部分回流)。
   已统一到一个谓词:**join 触发 = 直接 children 子树全部静默**(task 终结 +
   `_subtree_quiescent`,终结事件沿祖先链上溯检查)。join ⟹ 可全额回收 ⟹
   续命拿 `B − 全树实花 − fees`(诚实最大值,结构性攻击组装饿死);同 seed 板内容
   可复现;spawn-rejected 的 KNOWN RACE 顺带关闭(§6"不烤入串行化"的反对被
   重新裁决:agent 无时间原语,它无法作用的协调缺口是调度噪声不是涌现空间)。
   活性测试(拒绝重入深链下轮次必收尾)+ 等待顺序断言已加。

   **候选变量(账本重跑之后,与挡位同窗口,勿与记账修复叠跑)**:spawn 显式
   `inherit` 字段——至多一个继承 scriptio 继承(父余额+回收款+join context),
   goal 由父撰写;缺省=父续命(今日语义),fire-and-forget 须显式 `inherit:none`
   (谁选 none 本身是行为数据)。这把"谁组装"变成 agent 决策,正对组装病灶;
   与挡位(给多少)同属"分配代理权归还"家族,一次 schema 变更一起进。
2. **修完重跑**——~~2×2~~ 砍成**同经济配对 6 轮**(2026-07-05 预注册,settle-join 后修订):
   seed{13,17,23} × (round1 无注入 / round2 注入 round1 事实),全部账本经济
   (reclaim 默认开);legacy 格用既有 0/6 数据,不重跑。旧 round1 事实不可复用
   (坏帐经济的末态),round2 注入必须用新 round1 生成。
   **预注册预期**:
   - settle-join 使组装者预算 = B − 全树实花(诚实最大值)且 join 时板完整。
     **阴性对照修订**:seed23 上轮 2.5×B 的 solve 应不再靠超支——若 round1 在 B 内
     组装者有钱、板完整**仍不组装/不 solve**,才定性纯行为病灶(P-blind/megagoal)。
   - 复刻测试:seed23 配对(上轮唯一干净 solve 0.78×B)——修复后再 solve → 干净
     信号 n=2;不 solve → 那个点也间接吃了泄漏。两个结果都 informative。
   - DV 不变:覆盖计划横跨 + 组装真运行 + 病灶三元组,solve 为 headline 非唯一。
   - 经济体检每轮必做:gauge 审计 0 错配 + 全树 nominal ≤ B×(1+slack)+ ledger
     journal 守恒(新仪器首航)。
3. **seed13 残余**(refund+注入齐仍败):留待守恒修复后重看,现在诊断没意义(预算被污染)。
4. **M3 treatment 因变量**(守恒修复后设计):测"跨轮反馈是否抬高差规划者的覆盖 tiling
   质量 / 消减 P-blind",而非 solve(refund 修复后 baseline 会重定)。
5. **然后才 P4 放量**:coupling{0,2}×n≥20,refund 守恒版 + slack 收紧后重估 M2 baseline。

## 2.5 配对 6 轮结果(2026-07-05,账本经济,fixtures `probe_m3_ledger_2026-07-05/`)

总 wallet $0.77;**6/6 轮 ledger_audit 守恒 delta=0,B 全硬**(实花+fees ≤ B+overdraft,
slack 4–9.5%,对照泄漏时代 2.5–3×)。reclaim 真流动($0.03–0.17/轮)。

| seed | round1(对照,无注入) | round2(注入 round1 事实) |
|------|---|---|
| 13 | 败:拒发级联(28 拒),板 0 文件 | 败:budget,**拒发→2,板 20 文件,读回✓** |
| 17 | **SOLVED**($0.361,cwh 0.958) | **SOLVED**($0.264,−28% 成本,板铺满 600) |
| 23 | 败:budget(阴性对照命中) | 败:budget,板 2→20 文件,cwh 0.992 |

**预注册判读**:
1. **正确记账单独充分(seed17,n=1)**:搁浅经济 0/2 → 诚实经济无注入即 solve。
   泄漏时代想测而被污染的"refund vs 反馈"判读,首个干净样本归 **记账**。
2. **阴性对照命中**:seed23 泄漏 solve(2.5×B)未复现;**干净复刻点也未复现**
   (0.78×B 那个 solve 间接吃了泄漏,预注册的双向 informative 走了坏的一支)。
   泄漏时代 seed23 全部 solve 归因泄漏。
3. **注入效果 = 失败下移一档,非翻转**:0/2 失败 seed 转 solve,但配对内
   P-blind 5→1、拒发 28→2 / 18→4、板 0→20 文件、组装读回 false→true;
   seed17 注入成功末态后 solve 保持且省 28%(n=1)。反馈动规划/派发层,
   不足以同轮凑齐"覆盖+组装+预算"三者。
4. **P-redig 在 round2 上升(0→49/53)是分母效应**:板存在才可能重挖,
   不作恶化判读;真挖需 per-read 归一。
5. 仪器注记:board_docs 解析按 doc 区间命名统计,内容式命名(seed13/r2
   20 文件计 0 覆盖)低估——覆盖度量对命名约定敏感,P4 前修。

**净格局**:经济衬底修复把 solve 从"泄漏赝品"变成"1/3 seed 真实可解";
跨轮机制事实注入稳定消减派发病灶但不改变 solve 结局(n=3)。M3 通道活、
方向对、幅度不够——下一杠杆按计划评估 heir/挡位(分配代理权归还)或
提高反馈消化级别,而非继续调 B。

## 3. 收尾账(2026-07-05 结题时点)

**已全部 commit**:BudgetLedger + settle-join(trenni)、注入器(含病灶事实块)、
reentry_forensics、probe_m3 驾驶器、ledger_audit 体检件、全部测试与 fixtures
(泄漏时代 11 轮 `probe_m3_feedback_2026-07-04/` 诚实留档 + 干净 6 轮
`probe_m3_ledger_2026-07-05/`)。

**已关闭的债**:refund inflight 泄漏(账本结构性关闭)、深链部分回流(settle-join)、
守恒假不变式测试(真 inflight 场景)、spawn-rejected 漏计当前 scriptio(spent_cost
盖戳)、injector 计价口径 + depth off-by-one。

**存续的债(转入活计划)**:
① enforcement slack(per-job `max_total_cost` 非紧,实测 4–9.5%;账本记 overdraft
  不掩盖)——P4 放量前收;
② board_docs 覆盖解析对命名约定敏感(内容式命名低估,seed13/r2 20 文件计 0)——P4 前修;
③ seed13/seed23 残余病灶精读(honest 经济下的 budget 级失败,组装前预算尽)——
  服务于下一杠杆选型;
④ 候选变量 heir(`inherit` 字段)+ 挡位:分配代理权归还,一次 schema 变更,
  作为下一个独立实验变量(见 §2.1 末)。
