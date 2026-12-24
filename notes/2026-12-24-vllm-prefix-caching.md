# vLLM 前缀缓存机制（2026-12-24 学习笔记）

来源：
- vLLM 官方设计文档 Automatic Prefix Caching（v0.18.1）：https://docs.vllm.ai/en/v0.18.1/design/prefix_caching/
- 仓库：https://github.com/vllm-project/vllm （Apache-2.0）

## 机制要点（官方事实）

1. **只缓存满 block**：未填满的尾块不进缓存。共享前缀差几个 token、没对齐 block 边界，整块不命中。
2. **块哈希 = 父哈希 + 本块 token + 额外键**：哈希链意味着前缀任何一处不同，后面所有块全部失效。变量部分必须放在共享前缀之后。
3. **cache_salt**：可把缓存复用限制在同一信任组内，防时延侧信道（通过响应快慢推测别人缓存了什么）。
4. **淘汰是 LRU，尾块先淘汰**：并发升高时缓存被挤掉，前缀亲和的收益会被淘汰吃掉。

## 与 PACER 的对应

- 前缀亲和路由的前提是目标副本的缓存还在；LRU 淘汰决定了亲和收益的上限和有效期。
- 保守准入的意义：限制并发/排队，避免缓存被新请求冲掉后所有人一起变慢。

## 首个 bench 实验设计（待服务器确认 GPU/Docker 后执行）

变量与梯度：
- 共享前缀长度：0 / 512 / 2k / 8k token × 冷缓存 / 热缓存，测 TTFT
- 错位对照：共享前缀故意错位半个 block，看命中是否骤降（验证满块规则）
- 并发梯度：1 / 4 / 16 / 32，找 LRU 淘汰拐点（TTFT 开始回升的并发数）
- cache_salt 对照：同 salt vs 不同 salt 的 TTFT 差异

记录要求：固定模型与 vLLM 版本、GPU 型号与显存、block size、gpu-memory-utilization；原始 CSV 进 `experiments/`，结论写清数据口径（TTFT 中位数/P95）。

## 待验证（推测，测完再改）

- 错位半块时命中率是否直接归零，还是只损失错位块之后的部分
- 并发拐点与显存大小（可缓存 block 数）的关系是否近似线性
