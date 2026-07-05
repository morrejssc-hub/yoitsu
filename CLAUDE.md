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

## 后备 LLM 渠道 A:sensenova(优先后备,已验证忠实转发)

官方余额不足/不可用时的**首选后备**。已验证:同名 `deepseek-v4-flash`、响应形状与官方一致
(含 reasoning_content);唯一差异是 usage 不报 cache hit/miss,wallet 成本列会按全 miss
高估,机制层 nominal 不受影响。

- **Key**:`/root/novole/.sensenova.key`(仓库外,不入 git,权限 600)。
- **Base**:`https://token.sensenova.cn/v1`(**含 `/v1`**)。
- **Model**:`deepseek-v4-flash`(与官方同名,切换只改 KEY/BASE 两个变量)。

```bash
export LLM_API_KEY=$(tr -d '\r\n' < /root/novole/.sensenova.key)
export LLM_API_BASE=https://token.sensenova.cn/v1
export LLM_MODEL=deepseek-v4-flash
```

## 后备 LLM 渠道 B:wzw 中转(次选)

第三方合租代理,非官方直连;仅作**后备**,默认仍优先上面的官方 DeepSeek 渠道。

- **Key**：`/root/novole/.wzw-deepseek.key`(仓库外,不入 git,权限 600)。
- **Base**：`https://wzw.pp.ua/v1`(**含 `/v1`**,与官方 DeepSeek base 的拼法不同,别搞混)。
- **Model**：`deepseek-ai/deepseek-v4-flash`(已验证可通,`"在的"` 回声测过)/ `deepseek-ai/deepseek-v4-pro`。
- 该渠道上其他模型(如 `gpt-5.5`)对通用 API 客户端有指纹限制(`channel:client_restricted`,检测到 curl 即拒),不适用,勿尝试绕过。

```bash
export LLM_API_KEY=$(tr -d '\r\n' < /root/novole/.wzw-deepseek.key)
export LLM_API_BASE=https://wzw.pp.ua/v1
export LLM_MODEL=deepseek-ai/deepseek-v4-flash
```
