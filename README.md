# llm-serving-lab

LLM 推理服务与调度实验：vLLM 部署与压测、前缀缓存、多副本路由与准入控制。

方向定位：AI Infra 推理服务层（部署、压测、KV Cache 与前缀复用、调度准入、性能分析），不做 CUDA 算子。理论背景来自 PACER（前缀亲和调度 + 保守准入），这里用真实框架验证。

## 结构

- `bench.py` — 流式压测脚本（标准库实现，测 TTFT / 总时延 / 输出长度，输出 CSV）
- `notes/` — 学习笔记：机制理解、官方文档要点、实验设计依据
- `experiments/` — 实验方案与结果记录（原始数据、对照表、结论）

## 笔记索引

- [vLLM 前缀缓存机制](notes/2026-12-24-vllm-prefix-caching.md) — 满块缓存、哈希链、LRU 淘汰，及首个 bench 的实验设计
- [SGLang RadixAttention 与 cache-aware scheduling](notes/2026-12-25-sglang-radixattention.md) — radix tree 索引 vs vLLM 满块哈希、lpm/dfs-weight 需显式开启（默认 fcfs）、防饥饿 aging，及三组对照实验设计
- [vLLM Chunked Prefill 与 token budget 调度](notes/2026-12-26-vllm-chunked-prefill.md) — V1 默认开启、decode 优先+prefill 切块、`max_num_batched_tokens` 三档对照实验设计与预写判定标准
- [多副本路由与负载倾斜：llm-d 亲和过滤 + TTFT 闸门](notes/2026-12-28-llm-d-multi-replica-routing.md) — 亲和做过滤不做打分、纯亲和必热点、饱和破粘与校准不可抄，及两副本缩小版三策略对照设计
- [vLLM 准入控制三层上限](notes/2026-12-29-vllm-admission-control.md) — 运行/排队/prefill 积压三道门、503 早拒绝、TTFT 公式定 token 阀，及四组对照实验设计
- [vLLM Router：Program 级调度](notes/2026-12-31-vllm-router-program-scheduling.md) — 请求级路由之上加 Program 亲和+RequestPool 准入+Progress-TTL，binding_only 消融、token 计数不准反噬，及四组对照实验设计
- [准入控制小实验](experiments/admission-control.md) — 固定并发上限下排队 vs 拒绝的对照方案

## 约定

- 实验结论必须带原始数据和复现命令，不写没测过的数字
- 模型与框架版本固定记录，换版本重测
- 学习笔记注明来源链接和日期，区分官方事实与自己的推测
