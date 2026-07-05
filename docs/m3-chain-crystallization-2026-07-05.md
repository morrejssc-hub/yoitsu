# M3 链式结晶实验:预注册(2026-07-05)

> 承接 `v1-next-plan.md` §0(07-05 更新)与 `m3-probe-and-refund-2026-07-04.md` §2.5。
> 配对探针已证:单次失败事实注入使派发层病灶下移一档(拒发 28→2、P-blind 5→1、
> 板 0→20 文件),但 0/2 失败 seed 翻转 solve。本实验测的是原假设的本体——
> **跨轮结晶**:病灶是否随累积注入逐轮消减,而非单次注入是否翻转。
>
> §6 之后为执行记录,预注册部分(§1–§5)开跑后不改。

## 1. 假设

- **H1(主,派发层单调性)**:round k 注入 round 1..k−1 的全部末态事实后,
  派发层病灶随轮次单调消减——spawn_rejected↓、P-blind 段数↓、板覆盖↑、
  组装读回→true 且保持。
- **H2(次,solve)**:链内 solve 概率随轮次上升(任一轮 solve 即链 solve)。
  探针已示单次注入不翻转;若 H1 成立而 H2 不成立,判读为"反馈消化天花板",
  指向下一杠杆(heir/挡位 或 level-2 消化),不加轮硬试。
- **零假设带**:无注入时各轮 i.i.d.,P4 M2 基线 cf2 臂(n=20)即平稳零假设:
  spawn_rejected 12.35 [9.65,15.10]、shared_read_back 0.850、solve 0.100。
  链内趋势走出此带且单调,归因注入。

## 2. 设计

- **链**:8 条,seed = P4 cf2 臂失败 seed 按 seed 序前 8:**11,13,14,15,16,17,18,19**
  (排除已 solve 的 12/25;不按失败形态挑选,防 cherry-pick)。
- **链长 5**:round1 = P4 已跑轮(fixtures `p4_m2_baseline_2026-07-05/seed{S}_cf2/`,
  零新成本);新跑 round2–round5,共 **32 新轮**。
- **注入口径(累积)**:round k 的 goal 尾部追加 round1..k−1 的**全部**末态事实
  通告,按时间序编号("previous attempt i of N")。通告仍纯事实
  (FORBIDDEN_WORDS 检查不变),`experiment-evo/prompts/agent.md` 不动。
- **regime 锁定 P4 档,一字不改**:B=0.40、n_docs=600、n_q=4、coupling=2、
  deepseek-v4-flash、predictive gate、ledger reclaim on、token ceiling 8M。
  模型本弧内锁死 flash(换模型 = 换 regime,B 的实际购买力都会变)。
- **执行序:wave-major**——先跑全部 round2(wave1),再 round3,依次;
  wave1 结束暂停走闸门(§4)。
- **失误处理**:round_error 不计 completed,resume 重跑;同轮二次错记
  permanent,该链**截断**(已跑轮全部进分析,趋势检验用截断长度)。

## 3. 终点与检验

- **主终点**(per-round,来自 analyze + reentry_forensics 事实层):
  `spawn_rejected`、`reentry_spawn_segments_no_shared_read`(P-blind)、
  `board_docs_covered`、`shared_read_back`。
- **检验**:每链对轮次算 Spearman ρ(方向按 H1),8 链符号检验
  (两侧 p<0.05);辅以各 wave 均值 vs P4 cf2 基线 95% CI 带的目视/bootstrap。
  P-redig 仅记录不判读(分母效应,见探针 §2.5 注 4),报 per-read 归一值。
- **次终点**:solve(链内累计)、nominal/wallet 成本、convention_intent、
  cross_writer_hit、注入通告 token 开销(goal 长度)。
- **判读矩阵**(预注册,防事后编故事):
  | H1 单调消减 | H2 solve 上升 | 判读 |
  |---|---|---|
  | ✓ | ✓ | 跨轮结晶成立(主张核心证据) |
  | ✓ | ✗(平台化) | 反馈动派发层但消化有天花板 → heir/level-2 |
  | ✗(一档后卡住) | ✗ | 单次效应=全部效应,累积无增益 → 换杠杆 |
  | 前期✓后期回退 | — | 通告堆叠稀释/干扰(检查 goal 长度混淆) |

## 4. 成本与闸门

- **预估**:P4 cf2 实测 nominal ~$0.35/轮、wallet ~$0.13/轮 →
  32 轮 ≈ nominal $11.2 / wallet $4.3。
- **硬帽**:累计 nominal $20(司机强制,超停);单轮 wallet cap $0.55。
- **wave1 闸门**(8×round2 后暂停,人工确认再放 wave2–4):
  ① 经济体检:ledger 守恒 8/8、gauge 8/8、overB max ≤ ~1.02;
  ② 注入确实生效:抽查 events 中 root goal 尾部含通告(construct validity);
  ③ 单轮 nominal ≤ $0.55、成本外推帽内;
  ④ wave1 方向初读(不判显著):spawn_rejected 配对差中位数符号。
- 后续 wave 间不强制暂停,司机可续跑;任何 permanent error ≥2 链时暂停人工看。

## 5. 产物

- fixtures:`packages/harness/tests/fixtures/m3_chain_2026-07-05/`
  (`seed{S}/round{2..5}/` 各含 events.jsonl.gz + run_meta.json + analyze.txt;
  `chain.jsonl` 一轮一行;`summary.md` 自动生成轨迹表)。
- 司机:`harness.chain_m3`(复用 probe_m3 机械件);注入器扩累积口径
  (`failure_feedback.apply_injection` 支持 pathsep 多源)。

## 6. 执行记录(开跑后追加)

### 6.1 wave1(2026-07-05,8×round2)——闸门通过

| seed | rej r1→r2 | board r2 | read_back | solved | overB | nominal |
|---|---|---|---|---|---|---|
| 11 | 14→6 | 11 | ✓ | ✗ budget | 0.988 | $0.368 |
| 13 | 15→0 | 150 | ✓ | **✓** | 0.399 | $0.155 |
| 14 | 16→9 | 6 | ✓ | ✗ budget | 0.998 | $0.376 |
| 15 | 12→20 | 12 | ✓ | ✗ budget | 0.999 | $0.350 |
| 16 | 17→0 | 600 | ✓ | **✓** | 0.583 | $0.227 |
| 17 | 4→9 | 600 | ✓ | ✗ budget | 1.003 | $0.365 |
| 18 | 16→9 | 0 | ✗ | ✗ spawn_rej | 1.000 | $0.381 |
| 19 | 15→18 | 100 | ✓ | ✗ budget | 0.999 | $0.345 |

- 闸门:① ledger 守恒 8/8、gauge 8/8、overB max 1.003 ≤ ~1.02 ✓;
  ② 注入通告在 events(supervisor.job.launched goal)抽查在场(seed11/19)✓;
  ③ 单轮 nominal max $0.381 ≤ $0.55,wave 计 nominal $2.567 / wallet $0.842,
  外推 4 wave ≈ $10.3 帽内 ✓;④ 拒发配对差中位数 −7(5 负 3 正)✓。
- 行为初读(不判显著):round2 即 2/8 solve(P4 基线 20 轮 2 solve);
  板覆盖 8 轮中 7 轮 >0(基线 r1 全 0 参照 seed13 事实通告);seed17 板打满
  600 仍败于组装前预算尽;seed18 唯一板 0 轮。
- 渠道:wave1 全程官方 DeepSeek;跑后余额 ¥16.92,wave2 后预计 ~¥10,
  wave3 起切 sensenova(同名同档,仅计费方变,见 CLAUDE.md 渠道 A)。

### 6.2 wave2 中断点(2026-07-05,用户主动暂停,4/8 round3 完成)

| seed | rej r1→r2→r3 | board r1→r2→r3 | solved 链内 | r3 失败类 |
|---|---|---|---|---|
| 11 | 14→6→**1** | 0→11→**122** | **r3 ✓**($0.295) | solved |
| 13 | 15→0→2 | 0→150→200 | r2 ✓,**r3 回落** | budget |
| 14 | 16→9→7 | 0→6→**0** | ✗ | spawn_rejected(板回落) |
| 15 | 12→20→8 | 0→12→**1** | ✗ | budget(板回落) |

- 4/8 链已 solve(11/13/16 + r2 的 16;链内累计口径 seed11、13、16 三条 +
  seed16 r3 未跑)。**新信号两条**:① seed11 呈教科书单调链
  (败→败但消减→solve);② seed13 r2 solve 后 r3 回落——solve 不自动保持,
  与探针 seed17"成功后保持且省 28%"相反,判读矩阵第 4 格(堆叠稀释)证据。
  拒发单调性 4/4 成立(11/13/14/15 的 r3 均低于 r1),但板覆盖 14/15 两链回落。
- 断点:seed16–19 的 round3 未跑(seed16 r3 被中断,partial 目录已清,
  未计成本几分钱级)。**续跑命令原样**:
  `uv run python -m harness.chain_m3 --max-round 3`(wave2 补齐),
  之后 `--max-round 5`(wave3–4)。断点在 chain.jsonl(12 行)自动跳过已完成轮。
- 成本至此:campaign nominal $3.94 / wallet ~$1.3;官方余额 ¥13.89,
  wave2 补齐(4 轮 ≈ ¥5)后剩 ~¥9,wave3 起按计划切 sensenova。

### 6.3 修正案(2026-07-05,wave2 中断点上,开跑 wave3 前)——通告升 v2(结构层)

**动因**:wave1/2 初读显示反馈载体贫瘠可能是瓶颈(seed13 r2 solve 后 r3 回落,
成功通告里"怎么成的"信息量趋近零);且 v1 通告携带内容侧信息(shared 文件名、
板覆盖数),给"solve 提升=内容搬运而非行为结晶"留了攻击口。

**改动**(用户裁决:注入只准结构性事实):
- **v2 通告 = 纯结构/经济层**,从 BudgetLedger journal 读:每个直接子任务的
  spawn 参数(share)与结果(completed 与否、subtree spend、returned 余额、
  写文件**计数**、子树 job 数),加原有聚合(jobs/depth/重入/预算/拒发/answers)。
- **内容盲保证(测试卡死)**:无文件名、无 doc id、无板覆盖数、无 goal 文本
  ——上一轮任何题目侧信息不进下一轮。v1 的 shared 文件名列表与 covered N of 600
  行在 v2 中删除。
- **阶跃点统一 r4**:剩余 4 轮 round3 仍用 v1(与已跑 r3 口径一致);全部 8 链
  从 round4 起切 v2(`--v2-from-round 4`,司机在 log 记 level)。链内
  r2/r3(v1)→ r4/r5(v2)构成统一阶跃:若轨迹在 r4 集体跳变,信息密度/内容盲
  载体的作用可从"轮次累积"中分离。
- H1/H2 检验不变;新增观察项:r4 阶跃差(v2−v1 相邻轮差 vs v1 内相邻轮差)。
