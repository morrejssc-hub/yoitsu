# Yoitsu — 设计文档

> 研究底座:观察 LLM agent 在**自主委派**下**涌现的协作结构**。
> 本目录是设计正典;实时进度/决策见 auto-memory(`~/.claude/projects/-root-yoitsu-lab/memory/`)。
>
> **[迁移状态]** palimpsest 单元已迁移可运行;trenni(编排器)、credit 守恒、weighted-reference-count 终止、可重入父、共享 spawn-tree KV root、v1 任务 harness **均尚未实现**。本目录各文档是 Gen-2 **目标设计**,不是当前代码的描述。

## 目的

真实目标是 **自主委派涌现结构**——当 agent 能自决 spawn/kill 子 agent、连成什么图由它自己运行时决定,会不会长出我们**没 author** 的协作结构。不是复刻产线式 orchestrator-worker(那是工业界主流、不难);要的稀薄之物是**结构本身的涌现**。

**方法论:涌现不在裸系统里"自然"发生,得搭仪器**(像 Bénard 对流胞要 held 住温度梯度)。每个"涌现必要条件"都被 clamp 成受控变量;clamp 完只剩**一个拧不动的旋钮**=LLM 有没有能力利用这个梯度。那一个未知,就是研究问题;其余全是把它孤立出来的脚手架。null 也 informative(精确定位能力缺口)。

## 这一版的目标任务(v1)

给**最小机制**(单一通用 role + spawn + 可重入父 + 内容寻址软图 + 紧 credit)+ 一个**超线性单节点成本**的任务,赌 agent 在共享存储上自长出 **memoization**(算前查、算后贴)以及让互不相识的兄弟节点**互相找到结果的寻址约定**。**寻址约定 = 主因变量。**

- **主任务**:植入式"调查 / 取证"合成(~200 doc,答案=植入事实链,GT 可机判;超线性来自上下文退化,叶子是 LLM 最强项)。
- **control**(冻 evo)**vs treatment**(开 evo meta 层)= schema 熵是否收敛。

铁律:**原语只能是 mechanism,协调 policy 必须 agent 自搭**;条件是仪器不是彩票。详见 `experiment-v1-emergent-memoization.md`。

## 阅读顺序

1. **`palimpsest-architecture.md`** — 概念层:名词(palimpsest/scriptio)、credit、spawn/done、存储三分、组合 workspace、§2.5 单一通用 role。
2. **`experiment-v1-emergent-memoization.md`** — v1 实验:目标任务、给什么(apparatus)、超线性经济学、硬图/软图、bilevel=一个 role 两个层、预测涌现、度量、informative null。
3. **`dag-convergence-experiment-design.md`** — ⚠️ 已被 v1 取代,留作历史(部分基建坑记录仍有参考)。
