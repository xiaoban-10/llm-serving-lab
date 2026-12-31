# vLLM Router：从请求级路由到 Program 级调度（Agent 工作负载）

日期：2026-12-31（早上学习）
来源：
- vllm-project/router https://github.com/vllm-project/router （2026-12-31 实查：586 星、Apache-2.0、未归档、main commit a4f4651；免费自托管，模型调用另算；未装未运行）
- Program scheduling 文档 https://github.com/vllm-project/router/blob/main/docs/program_scheduling/program-scheduling.md
- KV-aware routing 文档 https://github.com/vllm-project/router/blob/main/docs/load_balancing/kv_aware.md

## 官方事实

1. **两层路由**：请求级策略有 round_robin / random / consistent_hash / power_of_two / cache_aware / kv_aware；其上可选 Program scheduling，把相关请求归成长期 Program，在后端逻辑容量不足时把请求留在 Router 的 RequestPool，并用 Progress-TTL 保护短工具调用间隔内的可复用 KV。没有 Program 元数据的请求继续走请求级策略，默认严格 opt-in（`vllm_xargs.agentic_context`），不假设现有 agent 已发这个字段。
2. **binding_only 是干净的消融开关**：只保留 Program 身份与初始 Rank 绑定，绕过 RequestPool 准入、Progress-TTL 暂停与恢复调度——官方明说用它分离「亲和收益」与「准入/保留收益」。
3. **Progress-TTL 是算出来的、不是拍的**：冷 prefill 成本用二次模型（截距+线性+二次，系数须按目标模型/硬件/并行配置离线校准，内置值只是参考、启用时发警告）；cache-miss impact 再乘混批 decode 干扰因子 `(2 - alpha)`；TTL 在连续性窗口成熟后拟合实际返回间隔分布，选估计效用最高的时长，0 也是候选（工具间隔太长就自然给短/零 TTL）。
4. **准入看 token 容量而非请求数**：`token_capacity_per_dp_rank` 给出每 Rank 逻辑 KV-token 容量后才有 token 级准入、增长预留、跨 Rank headroom 检查（默认 cross_rank_headroom_ratio=1.2，迁移保守）；不给就退回 Program 计数护栏。恢复顺序：过期 force-resume 优先、再按优先级、同层 MRU（可改 FCFS），跨 Rank 恒 FCFS——防饥饿与亲和分开管。
5. **token 计数不准会比不开还慢**：官方 E2E 记录紧容量下 estimated 计数+Program 调度 762.5s，比无调度 340.0s 还慢（误拒绝+强制恢复抖动），exact 计数 240.0s 最快。准入决策的输入事实质量是一等变量。
6. **kv_aware 的前提很硬**：worker 须开 prefix caching、`sha256_cbor` 哈希与 Router 一致、发完整 32 字节块哈希的 KV 事件（增量+replay 开着才能恢复漏事件）；事件发现端点未认证，worker 端口须限在 Router 私网。缓存打分有共享准备 deadline（默认 1000ms），超时 worker 跳过打分只按负载。
7. **调参顺序**：先造可比压力点（回放固定依赖与工具间隔；token 缓存命中率用 `vllm:prompt_tokens_cached_total / vllm:prompt_tokens_total`，不要用 lookup 计数冒充；基线约 80% 命中是受控评测压力点、非生产目标）→ 先验证 KV 保护真的提升 token 命中 → 再调准入（命中升但吞吐/完成时间退，说明准入压掉了有用并发）。

## 我的推测 / 与 PACER 的对照

- Program scheduling 几乎就是 PACER 两件套的工业形态：前缀亲和（binding/kv_aware）+ 保守准入（RequestPool/token 容量/增长预留），再加一个 PACER 没有的维度——**时间**：工具调用间隔决定 KV 值不值得保，Progress-TTL 把「保多久」变成成本模型+返回间隔分布的优化，而不是固定 TTL。
- binding_only 消融与 PACER 返修的消融设计同构：亲和-only / 准入-only / 两者全开 / 都关，四组才能把收益归因说清；官方把这个开关做进产品，说明审稿人/工程师都认这个归因问题。
- estimated 计数反噬（762.5s vs 340.0s）是「准入保守的前提是状态估计可信」的现成证据：估计偏大→误拒绝+抖动，保守从保护变伤害。PACER 的保守准入若被问「估计不准怎么办」，这组数字（注明是官方 E2E、非自测）可作工业对照。
- 586 星、2025-07 建仓，Program scheduling 明显是新功能（文档含大量边界与诊断指标）；引用时标日期与 commit，不当成熟默认行为。

## 实验设计（待验证，实验室服务器到手后）

两副本 vLLM + vllm-router，agent 风格回放负载（多轮、轮间工具间隔分短/长两档、共享系统前缀）：
- A 组：round_robin（无亲和无准入基线）
- B 组：consistent_hash / cache_aware（只有亲和）
- C 组：Program scheduling + binding_only=true（Program 亲和、无准入/TTL）
- D 组：Program scheduling 全开（token 容量按实测 KV 容量设、系数先用参考值并标注未校准）
判定标准预先写死：主指标任务完成时间与 token 缓存命中率；D 须同时优于 B 与 C 才算准入/TTL 有增量价值；长工具间隔档 D 不得显著差于 B（TTL 应自动收缩）；记录 Router 队列等待与 force-resume 次数看抖动。系数校准单独一轮，不与策略对照混跑。

## 待验证问题

- 单机两副本（同卡分时或双卡）下 Program 调度的收益还剩多少，还是必须多 Rank 才显现？
- 参考系数未校准时 D 组是否重演 estimated 式反噬——校准误差容忍带宽多大？
- Progress-TTL 拟合需要多少样本才成熟（continuity window），冷启动期行为如何？
