# vLLM Chunked Prefill 与 token budget 调度

日期：2026-12-26
来源：
- vllm-project/vllm https://github.com/vllm-project/vllm （2026-12-26 GitHub 实查：99,596 星、2026-12-25T23:52Z 更新、Apache-2.0；免费自托管、无需 API Key，模型权重许可证另算。未装未运行。）
- 官方文档 `docs/configuration/optimization.md` 的 Chunked Prefill 一节（经 GitHub 实读 main 分支原文）

## 官方事实

1. **V1 默认开启**：chunked prefill 在 V1 中「enabled by default whenever possible」，不再是旧版文档里的实验特性需手动 `--enable-chunked-prefill`。查旧博客/旧版文档（v0.4–v0.6 写默认 512、需显式开启）会得到过期结论，实验前先记录 vLLM 版本并回读启动日志确认实际配置。
2. **调度顺序翻转**：开启后优先 decode——先把所有 pending decode 排进本步，再用 `max_num_batched_tokens` 的剩余 token budget 排 prefill；一个 prefill 装不进剩余 budget 就切块，只算一部分。旧的 V0 默认是优先 prefill 且 prefill/decode 不混批，长 prompt 会整段堵住正在生成的请求。
3. **为什么混批划算**：prefill 是 compute-bound、decode 是 memory-bound，混在同一步能同时喂饱计算与显存带宽；同时 decode 优先直接改善 inter-token latency（ITL）。
4. **唯一核心旋钮是 `max_num_batched_tokens`（每步 token budget）**，官方调参口径：
   - 小（如 2048）：每步混入的 prefill 少，ITL 更好；
   - 大：每步能推进更多 prefill，TTFT 更好；
   - 吞吐优先：官方建议 `> 8192`，小模型大显存尤其如此；
   - budget = `max_model_len` 时近似退回 V0 策略（但仍 decode 优先）。
5. **关掉它有硬约束**：禁用 chunked prefill 时 `max_num_batched_tokens` 必须至少等于 `max_model_len`，最长 prompt 要能在一个调度步内装下。做「关闭对照组」时不能只加 `--no-enable-chunked-prefill` 就完事，budget 不够会启动失败或截断上下文——这本身是实验记录里要写清的配置差异。
6. **新信号（官方文档同页）**：`--enable-prefill-progress` 可让引擎逐请求报告 prefill 还剩多少，路由器可按「剩余量」而非准入时估计给在跑请求定价；默认关、需要 Rust frontend（Python OpenAI server 不提供）。对 PACER 式准入/路由这是可观测性方向的一手线索，但当前 bench 走 Python server 用不上，先记不用。

## 推测（待实测，不要当结论）

- 实验室 8–48G 显存、7B 级模型下，budget 从 2048 提到 8192 的 TTFT 收益可能明显、ITL 代价可能有限，因为单卡算力余量与 A100 上的官方初始 benchmark 不同；必须实测，不能抄官方数字。
- 长短混合负载（少数 8k 长 prompt + 多数短对话）是 chunked prefill 收益最大的场景；纯短 prompt 负载下各 budget 档位可能几乎无差异——实验必须含混合组，否则会测出「没用」的假结论。
- budget 与前缀缓存有交互：共享前缀命中减少实际 prefill 计算量，等效放大每步能推进的请求数；两组实验（前缀缓存 / chunked prefill）不要同时改变量。

## 实验设计（预先写死判定标准）

固定：同一模型与版本、同一 `max_num_seqs`、前缀缓存开关固定（建议先开，与日常一致并记录）、输出长度固定（如 128 token，忽略 EOS 差异）。

负载三组：
- A 纯短：prompt ~512 token，并发 16/32；
- B 长短混合：80% 短（512）+ 20% 长（8192），并发 16/32，随机到达；
- C 纯长：prompt ~8192，并发 8/16。

变量：`max_num_batched_tokens` ∈ {2048, 8192, 16384}，外加一组禁用 chunked prefill（budget 设为 `max_model_len` 并在记录中标注）。

指标：TTFT p50/p95、ITL p50/p95（bench.py 需补逐 token 时间戳才能算 ITL，目前只测 TTFT/总时延）、吞吐（req/s 与 output token/s）、显存占用峰值。

判定标准（测前写死）：
- 若 B 组中 2048 档 ITL p95 比禁用组低 ≥30% 且吞吐损失 ≤10%，判定「混合负载下小 budget 值得」；
- 若 8192 档在 B/C 组 TTFT p95 最优且 ITL p95 不比 2048 档差 >20%，判定「8192 为默认档」；
- A 组各档差异 <5% 则记录为「纯短负载无需调此参数」，不硬凑结论。

## 对 PACER / 返修的用处

chunked prefill 是引擎内「decode 优先 + prefill 切块」的保守调度，与 PACER 的保守准入同构：都是先保在跑请求的时延、再用剩余预算接新活。返修补实验可借这个真实系统变量说明：准入层（PACER）与引擎层（chunked prefill）是两级预算控制，论文里应交代引擎层默认已开启、实验变量只动准入层，避免审稿人质疑收益其实来自引擎默认行为。
