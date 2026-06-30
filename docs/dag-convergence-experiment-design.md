# DAG 收敛实验设计

> 🛑 **已被 `experiment-v1-emergent-memoization.md` 取代(2026-06-30)。** 本文把靶子设成"spawn-DAG 收敛到固定 DAG",
> 经设计对话后该靶子被换掉:涌现改为可被**超线性成本强制**、且有 ground truth 可测的"黑板记忆化 + 寻址约定"。
> 本文留作历史(部分基建坑记录仍有参考价值),**新实验以 v1 文档为准**。
>
> ⚠️ **运行时部分已校正(2026-06-29 架构转向)。** 底座**不再是 yoitsu-v2**,而是 Gen-2 栈(见 `START-HERE.md`)。
> 实验**设计原则仍然有效**(确定性 scorer、consensus DAG、idle-completion 坑、两实验拆分)。
> 但第 4 节「边不能直接从事件读出」的核心坑**已被解决**:新架构里 spawn record-then-act 在子 job_id 确定时
> 就把带 `parent_job_id` 的 `supervisor.job.launched`/`enqueued` 写进 JSONL(`trenni/local_orchestrator.py`),
> **DAG 边落盘即完整,不再需要复刻哈希反推**。第 2/6 节里的 evaluation.score / podman / 3.14 等已作废,以 START-HERE 为准。
>
> 重建于 2026-06-29。目标:把 agent 编排底座放到单一可量化任务上,看 spawn-DAG 是否**收敛**到特定 DAG、有无**涌现**协作结构(对标 The Fast Gemma Challenge)。
> 前置事实见 `yoitsu-repo-topology.md`。本文档已按实地校正(旧调研的运行时假设被证伪)。

## 0. 一句话现实检查
能不能开跑,卡在三件**基建**上,不是实验本身:(1) 容器化运行时已是硬约束(无 subprocess 后端);(2) spawn-DAG 边无法直接从事件流读出,得自建重建器;(3) 可编辑拓扑两个仓库都没有,纯新建。先建这三件,实验才有意义。

## 1. 拆两个实验
- **实验 A(baseline / 结构稳定性)**:固定 bundle,多跑 N 次。测 LLM 随机性下 spawn-DAG 的稳定性。**不开演化。**
- **实验 B(自演化 / 收敛性)**:开演化跨代,测自演化是否收敛到固定拓扑。
- 两实验**分别设 role cost budget**(它是隐式正则,会影响终止与拓扑)。

## 2. 确定性标量 scorer(从 Fast Gemma 真正要移植的东西)
- 噪声 reward 只游走不收敛 → 必须确定性标量 + 显式保留最优。
- 🔴 **没有现成的 `evaluation.score` 事件**。落地两选一:
  - (a) 把标量写进 `coordinator.analyzer.result` 的 `data.output`(约定一个 `score: float` 键),analyzer 已是合法事件源,改动最小。
  - (b) 在 contracts 加一个新事件类型(更干净,但要动 schema + 所有消费方)。
- 推荐 (a) 起步。scorer 本身用确定性判据(参考 v1 evaluator 里已有的 `evaluate_lua_syntax`(`luac -p`)、`check_dynamic_constraint`(字符串匹配)——这两个函数确定性,但 v1 里只是给 LLM 当工具,没在 Python 层自动调;移植时直接在 capability 里自动跑,emit 标量)。

## 3. 让 optimizer 能改 DAG 拓扑本身(纯新建)
- 现状:v1 optimizer 只能产出指向 `factorio/scripts/*.lua` 的 `ReviewProposal`,`action_type` 锁死 `improve_tool`,`task_template.role` 锁死 `implementer`。**改不了 prompt/role/spawn 结构。**
- 实验 B 要的是 optimizer 能改 **role/spawn 定义**(拓扑本身),不止改 prompt。
- 落地思路:把"拓扑"做成 bundle 内一份可演化的声明文件(role 表 + spawn 规则),让 optimizer 的提案能改这份声明 → 下一代 bundle SHA 反映新拓扑 → 经 EvolutionProjection 的 candidate/audit 流被选择。这样代际轴(SHA)和拓扑轴对齐。

## 4. 度量:从事件流重建 spawn-DAG(核心坑)
- 节点 = role type,边 = A spawn B 计数。
- 🔴 **边不能直接从事件读出**:spawn 事件 `agent.job.requested` 的 payload 只有父 `job_id` + `jobs:[{role,...}]`,**没有子 job_id**。子 job_id 由 trenni 内存里算:
  `uuid5(NAMESPACE_URL, "job|sibling|{task_id}|{event_id}|{role}|{index}")`(orchestrator.py:728)。
- 两条路:
  - (a) **analyzer 复刻这个 `_stable_id` 哈希**:从 `agent.job.requested` 取 `event_id`+父 `job_id`→查 `task_id`→按 index 重算子 job_id→连边。可行但脆(依赖白盒、随 trenni 改而坏)。
  - (b) **加字段**:给 `JobDescriptor` 加 `child_job_id`,或让 `supervisor.job.queued` 带 `spawner_job_id`。一改,边就自足可读。推荐为实验长期做 (b)。
- 收敛判据:边频方差压平 / 代际间编辑距离压平。
- 涌现判据:N 次跑叠成**频率加权 consensus DAG**,看有没有意外高频边(计划外的稳定协作结构)。
- 数据源:pasloe `GET /events?type=agent.job.requested`(+ `supervisor.job.queued` 拿子 job 落地)。离线用 JSONL 服务时直接读 `/tmp/events.jsonl`。

## 5. 已知坑
- **idle-completion**:planner-join 读完子任务结果后可 idle(完成),这让**终止位置带随机性** → 污染拓扑度量。实验期加**显式 done** 信号,别靠 idle 自然终止。
- **role cost budget 是隐式正则**:影响终止和分支宽度,两实验分别设、记录在案。
- **EvolutionProjection 不追拓扑**:只追 bundle SHA。它当代际轴 + 选择信号可以,拓扑提取(第 4 节)必须自建 analyzer。

## 6. 建议第一步(已按实况修正)
1. `cd yoitsu-v2 && uv python install 3.14 && uv sync`。
2. 离线验证底座可用:`PASLOE_PUSH_KEY_{TRENNI,COORDINATOR,RUNNER}=x uv run pytest trenni/tests contracts/tests coordinator/tests -x -q`。
3. **决定容器路线**:8c8g 装 podman + `scripts/build-images.sh dev` 构建 coordinator/runner 镜像(需出网拉基础镜像)。这是跑真 job 的前置,无法绕过。
4. 准备 LLM:设 `OPENAI_API_KEY` 或 `OPENAI_BASE_URL`(可指向代理后的兼容端点)。
5. 起 `scripts/pasloe-jsonl.py`(离线事件存储)+ `uv run trenni`,用 `scripts/smoke-factorio.sh --service-only` 验证服务起得来。
6. 写 spawn-DAG 重建/叠图脚本(对 `agent.job.requested` + `_stable_id` 逻辑,或先加 `child_job_id` 字段)。
7. 移植 evo 5 角色 + bundle.yaml + 确定性 scorer capability(见 topology 文档第三节 B/C)。
8. 跑通一个最小 job → 再上实验 A → 再开实验 B。
