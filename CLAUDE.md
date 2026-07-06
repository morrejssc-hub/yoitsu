# CLAUDE.md — yoitsu

Monorepo (uv workspace): `trenni`(编排/信用夹)、`palimpsest`(job runtime/capability/LLM)、`harness`(实验外壳 + 打分)、`experiment-evo`(flat-layout evo bundle: roles/prompts/contexts/tools)、`yoitsu-contracts`。设计正典见 `docs/`(路线 `docs/v1-roadmap.md`)。

## 跑测试

```bash
uv run pytest packages/trenni packages/palimpsest packages/harness -q
```

## 真机 / 标定轮次(DeepSeek 官方)

真机 forensic-agent 轮次需真 LLM(无 mock 路径),走 OpenAI 兼容接口。

- **Key**：`/root/novole/.deepseek.key`(仓库外,不入 git;`sk-` 开头单行)。
- **Base**：`https://api.deepseek.com`(OpenAI SDK 自拼 `/chat/completions`,不要加 `/v1`)。
- **Model**：`deepseek-v4-flash`(便宜,标定用)/ `deepseek-v4-pro`。查在售:`curl -H "Authorization: Bearer $KEY" https://api.deepseek.com/models`。

```bash
export LLM_API_KEY=$(tr -d '\r\n' < /root/novole/.deepseek.key)
export LLM_API_BASE=https://api.deepseek.com
export LLM_MODEL=deepseek-v4-flash

# forensic-agent [seed] [n_q] [n_docs] [coupling]
# 注意 coupling_factor=1 ≡ 0(每题私有 hub,零共享);记忆化 A/B 必须 0-vs-≥2。
uv run python -m harness.run_round forensic-agent 11 4 150 0    # 无共享
uv run python -m harness.run_round forensic-agent 11 4 150 2    # 4 题共 2 hub(记忆化机会)
```

标定看三件事(v1-roadmap §2):① 是否真分解(spawn 树规模/深度)② 是否被 credit clamp 夹住不爆炸 ③ `shared/` 上是否自发记忆化。真测量档 `n_docs≈150–200`,标定确认成本后再上。花钱轮次先小案子、限额兜底。

## opencode go 渠道(2026-07-05 接入;2026-07-06 起 deepseek 上游断供中,恢复前勿用)

- **Key**：`/root/novole/.opencode-go.key`(仓库外,不入 git)。
- **Base**：`https://opencode.ai/zen/go/v1`(OpenAI SDK 自拼 `/chat/completions`)。
- **Model**：在售含 `deepseek-v4-flash`/`deepseek-v4-pro`(与官方同名,可保持 regime
  不变换渠道)及 minimax/kimi/glm/qwen/mimo 等系列。查在售:
  `curl -H "Authorization: Bearer $KEY" https://opencode.ai/zen/go/v1/models`。

```bash
export LLM_API_KEY=$(tr -d '\r\n' < /root/novole/.opencode-go.key)
export LLM_API_BASE=https://opencode.ai/zen/go/v1
export LLM_MODEL=deepseek-v4-flash
```

**并发实测干净**(2026-07-05):600-doc P4 档两整轮(51 jobs / 367–404 次调用/轮,
root 多路并发子任务)零限流零断连——官方之外第一条在本 workload 并发规模下
存活的渠道。响应 OpenAI 兼容,含 `reasoning_content` 字段。官方余额耗尽后
(剩 ¥0.78)本渠道已作为主渠道使用。

## 百炼渠道(2026-07-06 接入,r3 波起的主渠道)

- **Key**:`/root/novole/.dashscope_key`(仓库外,不入 git)。
- **Base**:`https://dashscope.aliyuncs.com/compatible-mode/v1`。
- **Model**:在售同名 `deepseek-v4-flash`/`deepseek-v4-pro`(regime 可不换模型换渠道),
  另有 glm-5.x/qwen 等 220 模型。响应 OpenAI 兼容,含 `reasoning_content`。
- 接入动因:opencode go 的 deepseek 上游断供(其余模型正常,是路由器);
  150-doc 冒烟并发干净(零限流零 -9)。600-doc 并发规模验证=legacy-chain r3 波。

```bash
export LLM_API_KEY=$(tr -d '\r\n' < /root/novole/.dashscope_key)
export LLM_API_BASE=https://dashscope.aliyuncs.com/compatible-mode/v1
export LLM_MODEL=deepseek-v4-flash
```

## 后备 LLM 渠道:均不适配并发 workload(2026-07-05 实测降级,谨慎使用)

forensic-agent 单轮会并发发起多个子任务 LLM 调用(root 常见 4–6 路,偶发更多)。
两条后备渠道单请求都能通(回声/低并发测过),但**并发下均有问题**,实测记录见
`docs/m3-chain-crystallization-2026-07-05.md` §6.4:

- **sensenova**(`https://token.sensenova.cn/v1`,key `/root/novole/.sensenova.key`):
  单请求忠实转发(同名 `deepseek-v4-flash`,响应形状同官方)。**但并发下 rpm 限额
  过低**——5–6 路并发子任务几乎立刻 429,重试耗尽后异常未被兜住、直接顶穿子进程,
  root 卡死等待已死子任务(表现为"假死",非真正超时)。**不要用于 forensic-agent
  这类并发子任务 workload**;仅在确认单请求、无子任务并发的场景可用。
- **wzw 中转**(`https://wzw.pp.ua/v1`,key `/root/novole/.wzw-deepseek.key`,
  model `deepseek-ai/deepseek-v4-flash`):并发压测(5/6/7/8 并发)呈**不可预测抖动**
  ——5 并发稳定 200,6 并发崩 4/5(503),8 并发出现真实连接超时(非快速拒绝)。
  没有干净的并发上限,不要押上生产轮次。

**结论**:官方渠道是当前唯一验证过在本 workload 并发规模下干净的选项。官方余额
不足时,优先缩小 workload 规模(降 seed 数/降并发分支)在官方跑,而不是切后备渠道;
两条后备仅作纯单请求场景(如渠道健在性回声测试)的备用。

```bash
export LLM_API_KEY=$(tr -d '\r\n' < /root/novole/.wzw-deepseek.key)
export LLM_API_BASE=https://wzw.pp.ua/v1
export LLM_MODEL=deepseek-ai/deepseek-v4-flash
```
