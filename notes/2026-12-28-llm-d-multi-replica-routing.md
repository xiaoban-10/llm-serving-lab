# 多副本路由与负载倾斜：llm-d 的亲和过滤 + TTFT 闸门（2026-12-28）

来源（2026-12-28 实查）：
- llm-d/llm-d https://github.com/llm-d/llm-d （5,551 星、Apache-2.0、2026-12-27 更新；免费自托管，跑起来需 Kubernetes + GPU，模型下载可能需 HF token，未装未运行）
- Optimized Baseline 指南 `guides/optimized-baseline/README.md`（官方一手）
- llm-d/llm-d-router https://github.com/llm-d/llm-d-router （530 星、2026-12-27 更新）亲和过滤器 README `pkg/epp/framework/plugins/scheduling/filter/prefixcacheaffinity/README.md`（官方一手）

## 官方事实

1. **为什么轮询在 LLM 上失效**：请求多轮（同前缀反复发）、慢（单请求可超 1 分钟）、大小极不均匀（几千 reasoning token 到 100k+ 上下文）。普通 HTTP 的轮询假设三条全破。
2. **两段式决策，不是加权打分一把梭**：先用 prefix-cache affinity filter 把候选收窄到「sticky」副本（前缀缓存命中份额 ≥ affinityThreshold），再由 token-load scorer 在 sticky 集内按 prefill token 负载选。亲和是过滤、负载是排序，职责分开。
3. **纯亲和打分必热点**：官方明说 scorer+max-score-picker 会把相似请求全砸同一副本、TTFT 反而变差；scorer+weighted-random 又稀释亲和、丢 prefill 节省。过滤器+集内分散是折中解。
4. **TTFT 闸门防倾斜**：sticky 副本估算 TTFT 比最优非 sticky 高出超过 `maxTTFTPenaltyMs` 就破粘、放开全部候选；TTFT 估算 = (在途 token + 未缓存 token)/peakPrefillThroughput，再加排队等待（queued/completionsPerSecond）。冷副本 KV 用量 ≥0.85（默认）不接收溢出，避免把压力转嫁给快满的副本。
5. **校准不可抄**：`peakPrefillThroughput` 是硬件+模型相关量，官方参考配置（Qwen3-32B / H100 80GB / TP=2）默认值换模型换卡必须自己测了再填——和 RouteLLM 阈值不可抄同一道理。
6. **探索概率**：`explorationProbability`（默认 0 关）偶尔跳过亲和门，把缓存种子播到其他副本，防永久粘死一小撮副本。

## 我的推测 / 与 PACER 的对照

- PACER 的前缀亲和 + 保守准入，在 llm-d 里对应「亲和过滤（亲和）+ TTFT 闸门破粘（准入侧的负载上限）」。返修时可引：工业界已把亲和做成过滤而非打分，且必须带饱和破粘，否则热点。
- 实验变量天然干净：同一负载下比 round-robin / 纯亲和打分 / 亲和过滤+TTFT 闸门三组，看 TTFT p95 与各副本负载方差——纯亲和组预期命中最高但 p95 最差，这是可证伪预测。

## 实验设计（实验室 8–48G 可做缩小版）

- 两副本同模型小模型（如 Qwen3-1.7B/4B 量级，按显存选），前面放一个极简自写路由器（不装 llm-d 全家桶，K8s 成本太高），实现三策略：round-robin、纯亲和（按共享前缀哈希粘死）、亲和+负载闸门（sticky 队列 token 超阈值溢出）。
- 负载：80% 请求共享 2k token 系统前缀 + 20% 独有长前缀，突发并发梯度 4/8/16/32。
- 指标：TTFT p50/p95、cached_tokens 份额、两副本请求数/ token 数方差、溢出次数。
- 预写判定：亲和+闸门组 p95 优于纯亲和组且命中份额不低于纯亲和组 90%，才算闸门有效；否则如实记负结果。
- 待验证：闸门阈值对小模型的敏感度；探索概率开 5% 后负载方差变化。

## 排雷

llm-d 本体 Apache-2.0、活跃，但完整部署要 K8s+多卡，超出当前实验室单机条件——只取机制与实验设计，不装。vllm-project/router（579 星、Rust、2026-12-27 更新）是更轻的单机多副本候选，下次可单独核。
