# 预注册:传承层轮转 seed 链 campaign(2026-07-05,草案待签)

> 状态:**已签认开跑**(2026-07-05,用户签认 §5 两决策均按建议采纳)。
> 执行件已落(`harness.legacy_chain`,注入钩子在 `run_round.py`),
> wiring 冒烟另记 §7。上游:裁决折入 `v1-next-plan.md` §0(⏩⏩⏩⏩ 块),探针
> `m3-legacy-note-probe-2026-07-05.md`。

## 1. 问题与假设

M3 链式结晶 campaign(v2 通告,同 seed)已收 informative null:反馈能推
单轮行为,不能维持超过一轮。本 campaign 换掉两个设计件再问同一问题:

- **载体**:我们手工挤的 8 个数字 → root 自著遗训(总结策略本身归 agent)。
- **反压**:无回执单向堆积 → 读者侧显式处置(KEEP/ADAPT/DROP)+ 只注入
  上一轮遗训(条目要存活必须被每代重新携带 = 选择环)。

**H-L1(主)**:轮转 seed 链上,遗训携带的程序性知识使后续轮次表现优于
首轮(solve / 病灶指标),且改善可追溯到存活的遗训条目。
**H-L2(选择环)**:处置留痕存在且非平凡(既有 KEEP 也有 DROP);跨代
存活的条目偏向 seed 不变的程序性知识,任务事实条目被 DROP 或自然失效。

## 2. 设计

- **主臂 rotate**:每轮 `seed = chain + 100*(k-1)` 全新案子;唯一跨轮
  搬运物 = 上轮 root 遗训(verbatim 注入 + 处置指令)。任务事实泄漏
  自动失效 → 无注入侧过滤(LLM 闸门 = 卫生措施,后置)。
- **记忆化臂 memo**:同 driver,seed 固定。该臂继承事实合法(v1 记忆化
  初衷)。措辞按臂切换(`HARNESS_LEGACY_TASK=same|fresh`)。
- **round1 全新跑**(P4 基线无 legacy 字段不可复用);空遗训不截断链,
  作无载体轮记录(`legacy_in_len=0`)。
- regime:600-doc P4 档,B=0.40,cf2,n_q=4;渠道 opencode go
  (deepseek-v4-flash),并发已验证干净。

## 3. 终点(预注册)

1. **主终点**:round 层 solve 轨迹(按 k 汇总)+ 链层"连续 ≥2 轮 solve
   维持"(前 campaign 零例的那件事)。病灶三元组(P-blind / redig /
   拒发)为次级轨迹。
2. **遗训存活率**(质量口径,裁决定案):条目 = 遗训中一条建议单元
   (bullet/编号/段落级,离线人工切分);第 k 代存活 = 继任者处置为
   KEEP/ADAPT **且** 该条目(或其改写)出现在继任者自己的出向遗训中。
   存活率 = 存活条目 / 总条目,按代与按内容类别(程序性 vs 任务事实)
   分层报告。编码 rubric 先在冒烟链上试切一次再冻结。
3. **判据对齐检查**:每条存活条目标注"换任务仍有用?"(裁决判据);
   H-L2 预测存活集内该比例接近 1。

## 4. 预注册的混杂与防误读

- **噪音识别规则 = 预期结晶第一项**(生成器模板池为模块级常量、噪音/
  needle 实体池按构造不相交 → 该规则 100% seed 不变,一条即砍
  ~590/600 搜索空间)。**r2 跳变优先归因于它**,勿读作分解策略结晶;
  形态可能是一次性悬崖 → 平台。检查位:r1 遗训是否含格式/噪音规则,
  r2 是否 KEEP。确认平台后才考虑扩模板池(一行改动,现不建)。
- **轮次×seed 混杂**:rotate 臂上轮次效应与 seed 难度效应绑定。缓解:
  seed 日程固定且预注册(任意映射,无挑选);链为重复单元;§5 决策 b
  的配对 virgin 对照直接解耦 r2 波。
- **经济假象**:链间预算不传递;每轮 ledger 守恒照旧由 run_meta 审计。

## 5. 决策(2026-07-05 签认,已冻结)

a. **规模**:rotate 6 链(11,13,14,15,17,19)× 5 轮 = 30 轮 +
   memo 2 链(11,17)× 5 轮 = 10 轮;nominal 总帽 $20,分波闸门
   (`--max-round` 逐波放行,r2 波后检查:遗训非空率、处置留痕出现率、
   每轮成本)。
b. **r2 波配对 virgin 对照:做**。在 r2 的同批 rotated seed
   (111,113,114,115,117,119)上加跑无注入轮(+6 轮),把"轮次效应"
   从"seed 效应"里当场解出——跨任务转移的测谎仪,H-L1 的最强对照。
   执行零代码:virgin 轮 = `legacy_chain --chains <seed+100> --rounds 1`
   (round1 天然无注入),独立 out-dir。

## 6. 执行

```bash
export LLM_API_KEY=$(tr -d '\r\n' < /root/novole/.opencode-go.key)
export LLM_API_BASE=https://opencode.ai/zen/go/v1
export LLM_MODEL=deepseek-v4-flash

# 主臂,r1+r2 波(闸门暂停点)
uv run python -m harness.legacy_chain \
  --chains 11 13 14 15 17 19 --rounds 5 --max-round 2 --arm rotate \
  --out-dir packages/harness/tests/fixtures/legacy_chain_2026-07-05

# 记忆化臂(独立 out-dir)
uv run python -m harness.legacy_chain \
  --chains 11 17 --rounds 5 --max-round 2 --arm memo \
  --out-dir packages/harness/tests/fixtures/legacy_chain_memo_2026-07-05

# r2 波配对 virgin 对照(§5b:同 rotated seed,无注入)
uv run python -m harness.legacy_chain \
  --chains 111 113 114 115 117 119 --rounds 1 --arm rotate \
  --out-dir packages/harness/tests/fixtures/legacy_chain_virgin_2026-07-05
```

可续跑:round 完成判据 = run_meta.json 含 `solved`;重复调用自动跳过
已完成轮。

## 7. wiring 冒烟(预注册外,不计入终点)

150-doc 标定档,chain 11 × 2 轮 rotate(seed 11 → 111),
out-dir `/tmp/legacy_smoke`。验证三件:r1 遗训落盘非空;r2 goal 注入
含遗训与处置指令;r2 transcript 出现处置留痕。

**结果(2026-07-05,opencode go,三项全中)**:
- r1 solved,遗训 3540ch;r2 注入 3540ch,solved,出向遗训 3791ch
  (每代重新携带成立)。
- r2 goal 含 `PREDECESSOR NOTE` 与处置指令(events 命中)。
- r2 首响应给出**逐条处置**:4 条建议 KEEP×3 / ADAPT×1,各带一行理由
  ——且 ADAPT 那条恰是前代泄漏的角色名(navigator 等),继任者自行
  中和为本案角色:泄漏惰性化按设计发生,判据("invariant across
  cases")被 agent 自发引用。
- 成本:r1 nominal $0.212,r2 $0.034(n=1,不作 claim,仅记)。

## 8. r2 波闸门判读(2026-07-06 凌晨,22/22 轮收齐)

机械闸门三项:**过**。遗训非空率 12/16(链臂);处置留痕 6/6 载体轮
全中(KEEP/ADAPT/DROP 三词齐现);成本 nominal ≈$7.5 / wallet ≈$2.5,
帽内富余。渠道(opencode go,两路并发)零限流零断连。

实质判读(n 小,只定方向不定论):

| seed | rotate r2(+遗训) | virgin(无注入) | 配对读法 |
|------|------|------|------|
| 111 | ✗ | ✗ | 中性 |
| 113 | ✗ | ✗ | 中性 |
| 114 | ✗(无载体) | ✓ | 本底方差(两边同条件) |
| 115 | ✗ | ✗ | 中性 |
| 117 | ✓ $0.180 | ✓ $0.358 | solve 归 seed;**成本减半归遗训** |
| 119 | ✗(无载体) | ✓ | 本底方差(两边同条件) |

1. **rotate 臂 solve 层零可归因提升**:载体轮配对 1/4 vs 1/4,唯一
   "翻转"(chain17)被 virgin 对照拆穿为 seed 难度。测谎仪值回票价。
2. **成本层有一个方向信号**:唯一双臂皆 solve 的 seed117 上,遗训轮
   nominal $0.180 / wallet $0.049 vs virgin $0.358 / $0.115——与冒烟
   r2($0.034)同向。程序性知识的作用形态可能在 cost 不在 solve
   (呼应 f6fd8b5"cost 唯一硬维度"裁决)。r3+ 起 cost 轨迹列为
   与 solve 并重的观察维度。
3. **memo 臂 2/2 翻转**(17: ✗→✓,11: ✗→✓,r2 成本均低于 r1)——
   同 seed 继承干净生效,v1 记忆化命题首次在受控双链上成立。
4. **无载体轮 2 对同条件重复(114/119)全部反向**:本底方差极大,
   solve 层任何 n<10 的差异都不可读——survival 口径(条目级)因此
   更重要,r3+ 的判读重心放在遗训内容轨迹与成本,不做 solve 率检验。
5. **失败终局遗训缺口坐实**:4/16 链臂轮遗训空,全部对应 root 谱系
   以 `agent.job.failed` 终局(spawn 退出链 + 失败死,无一处触发遗训
   调用;JobFailedData 无 legacy 字段)。比预注册记档的 ceiling 缺口
   大一个量级,且专杀失败轮——恰是"从失败学"最需要载体的地方。
   **修正案 A(r3 波前,波边界统一变更)**:失败退出路径也触发遗训。

裁决:r3–r5 波在修正案 A 落地并补跑冒烟后放行;判读重心移至
条目存活率 + cost 轨迹。

## 9. 修正案 A 改判:真凶是 endgame 看门狗自杀,非"失败路径缺调用"(2026-07-06)

§8.5 的机制定性错了。取证(合成 failed 事件 + 事件时间线 + 代码路径):

- 7/22 轮(rotate 13r1/13r2/14r1/14r2/19r1 + virgin 111/115)root 重入
  进程被 SIGKILL(-9),死点在一次 `agent.llm.request` 飞行中。排除
  OOM(journal/cgroup oom_kill=0)与仓库内 stop/remove 路径。
- 真凶:`_run_endgame_call` 的看门狗——endgame/遗训最终调用超过
  `endgame_timeout_seconds`(默认 30s)即对自身进程 SIGKILL(§2.6
  "进程退出=终局"保证)。遗训调用复用该机器,给每个 root 退出点
  **多加了一次 30s 赌局**;两路并发拖慢渠道长尾 → 杀伤率远超历史。
  被杀 = 终局事件 + 遗训一起丢;静默死亡看门狗(0ec34c0)把这类死
  从"root 挂死"降级为合成 failed,chain13-r1 的兄弟重入因此活着跑完。
- **修**:harness 侧 `HARNESS_ENDGAME_TIMEOUT`(默认 120s)注入
  `LLMConfig.endgame_timeout_seconds`,所有 driver 生效。挂死上界仍在,
  只是躲开慢尾。"失败异常路径不触发遗训"仍属实但本波 0 实例,不动。
- **污染标注**:上列 7 轮的失败/空遗训部分归因于仪器(死点前的工作
  真实,组装/遗训被截)。r1+r2 波判读(§8)方向不变——被杀轮在配对
  表中均为双边失败或已标无载体;但 13/14/19 三链的链内轨迹进 r3+ 分析
  时须带 kill 标注(events 内 `synthetic:true` 可机读)。不重跑。

r3–r5 波:修复落地 + 150-doc 冒烟通过后按 §5 放行,两路并发维持。

## 10. 渠道切换记录(2026-07-06,波边界)

r3 波前 opencode go 的 deepseek 上游断供(flash/pro 一致快速 500,
glm 等其他模型正常——该渠道是路由器,glm 实际落 fireworks)。官方
余额 ¥0.62 不足以承载。经用户裁决切**百炼**(DashScope compatible-mode,
key `/root/novole/.dashscope_key`),在售同名 `deepseek-v4-flash`,
响应形状同官方(含 reasoning_content)——**regime 模型不变,仅换渠道**。
150-doc 冒烟(修正案 A 后首个)两轮全 solve、遗训跨轮流动、零 -9、
零限流。渠道为波边界对齐的潜在混杂,r1+r2=opencode go、r3+=百炼,
判读时同波内对照不受影响(virgin 对照与 r2 同渠道)。

## 11. 终读(2026-07-06,40/40 链轮 + 6 virgin 收官)

```
rotate  r1..r5 solve:  1/6 → 1/6 → 1/6 → 4/6 → 4/6
  chain11 ✗✗✗✗✓   chain13 ✗✗✗✓✓   chain14 ✗✗✗✗✗
  chain15 ✓✗✓✓✓   chain17 ✗✓✗✓✗   chain19 ✗✗✗✓✓
memo    chain11 ✗✓✓✓✓   chain17 ✗✓✗✓✗
成本:46 轮 nominal $14.28(帽内)/ wallet $3.26
```

1. **主终点命中**:"连续 ≥2 轮 solve 维持"旧 campaign 零例,本次 4 条
   (rotate 15 三连、13/19 两连;memo 11 四连)。rotate 臂 r4 跳变
   (1/6×3 → 4/6)且 **r5 维持**——旧 campaign r4 峰值→r5 全灭的
   形态没有重演。这是本研究线首次出现跨轮改善不回退。
2. **cost 轨迹强信号**:solve 轮成本随链龄崩塌——r1–r3 solve
   $0.18–0.33,r4–r5 solve 集中 $0.12–0.26(chain19 r5 $0.119 为
   全 campaign 最低)。链内看更陡:chain15 solve 成本 $0.31→$0.33→
   $0.16→$0.14。与 §8.2 预判一致:遗训的作用形态 cost 先于 solve。
3. **归因边界(诚实声明)**:r4/r5 无配对 virgin 对照(§5b 只做了
   r2 波),rotate 臂轮次与 seed 批次绑定——r4 跳变理论上可为 seed
   批次(311–319/411–419)偏软。反证据:跳变与任何仪器变更不对齐
   (渠道/超时改在 r3 边界,r3 仍 1/6);两个独立批次连续偏软概率低;
   链内 cost 单调下行与批次难度无关。**收尾探针候选**:virgin 补跑
   r4/r5 十二个 seed(约 wallet $0.8),一次性关死该混杂。
4. **memo 分化**:chain11 四连胜(首个跨轮记忆化稳定标本,成本
   $0.36→$0.29→$0.18→$0.35→$0.31);chain17 严格交替(✗✓✗✓✗)——
   同一设计同一案子,一链结晶一链震荡,行为层精读候选。
5. **仪器状态**:r3+ 零 -9(120s 超时修复生效);遗训非空 40/40
   (仅两条 ~110ch 残次:只写了开场白);百炼 600-doc 并发两路全程
   零限流零断连——正式接棒主渠道。
6. **待做(判读债)**:条目存活率编码(§3.2 口径,rubric 试切→冻结)
   ;chain17(双臂震荡)与 chain14(五轮全灭)行为层精读;噪音识别
   规则检查位(§4:r1 遗训是否含、后代是否 KEEP——r4 跳变是否恰是
   该规则终于被携带到位)。

## 12. 归因补跑终读(2026-07-06,virgin r4/r5 批 12/12,渠道配对=百炼)

| seed | 链轮(+遗训) | virgin | | seed | 链轮 | virgin |
|------|------|------|-|------|------|------|
| 311 | ✗ | ✗ | | 411 | ✓$0.13 | ✗ |
| 313 | ✓$0.21 | ✗ | | 413 | ✓$0.26 | ✗ |
| 314 | ✗ | **✓** | | 414 | ✗ | ✗ |
| 315 | ✓$0.16 | ✗ | | 415 | ✓$0.14 | ✓$0.31 |
| 317 | ✓$0.14 | ✗ | | 417 | ✗ | **✓** |
| 319 | ✓$0.37 | ✗ | | 419 | ✓$0.12 | ✗ |

- **seed 批次混杂关死**:virgin 在 r4/r5 seed 批上 3/12(25%),与历史
  底率一档(r1 1/6、r2 virgin 3/6)——批次不软。链轮同批 8/12。
- **不谐和对 7:2 偏向遗训**(链✓/virgin✗ 七格 vs 链✗/virgin✓ 两格)。
  精确二项 P(≥7/9)≈0.09 单侧 / ≈0.18 双侧——**方向强支持、n 小未达
  显著**。诚实结论:r4/r5 跳变归遗训累积的解释在配对对照下站住,
  seed 解释被排除;显著性需更多链或更长链。
- **两个反向格全落在病链**(314→chain14 五轮全灭、417→chain17 震荡):
  seed 可解而链失败——遗训对健康链是助力,对病链是中性或拖累。
  "链健康度"成为新的一级变量,精读优先级最高。
- **cost 配对再证**:唯一双✓格 415,链轮 $0.136 vs virgin $0.306
  (第三例同向:117、smoke、415)。
- 渠道注:opencode go 已恢复(200),本探针为渠道配对仍走百炼;
  后续新工作切回 opencode go。
