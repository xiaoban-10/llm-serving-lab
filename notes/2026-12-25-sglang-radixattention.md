# SGLang RadixAttention 与 cache-aware scheduling（与 vLLM 对照）

日期：2026-12-25。来源（一手，2026-12-25 核对）：

- 官方仓库 sgl-project/sglang https://github.com/sgl-project/sglang （GitHub 实查：40,177 星、Apache-2.0、2026-12-24 仍更新；引擎免费自托管、无需 API Key，模型权重许可证另算。未安装、未运行。）
- 调度参数源码 `python/sglang/srt/arg_groups/fields/schedule.py`（同仓 main）：`schedule_policy` 可选 `lpm / random / fcfs / dfs-weight / lof / routing-key / hrrn / shortest-prefill-first / uniboost`，**默认是 `fcfs`，不是 lpm**；`shortest-prefill-first` 带 aging factor 防饥饿（等待期间每处理一个 prefill token 就降低其排名，0 为关闭）；priority scheduling 支持 fcfs/lof/lpm/shortest-prefill-first/uniboost/dfs-weight/random/routing-key。
- 论文《SGLang: Efficient Execution of Structured Language Model Programs》RadixAttention 一节（经检索读到的论文文本）：请求结束后 KV 不丢弃，保留在 radix tree（压缩 trie）里做 LRU 缓存，支持前缀匹配、插入、淘汰；cache-aware scheduling 优先排共享前缀更长的请求，论文称在缓存装得下最长请求时，深度优先顺序可达最优命中率。

## 官方事实（机制）

1. **索引结构不同**：vLLM 前缀缓存是「满 block + 哈希链」（见 [2026-12-24 笔记](2026-12-24-vllm-prefix-caching.md)），命中粒度受 block 边界约束；SGLang 用 radix tree 按 token 序列索引，匹配的是最长公共前缀，分支处分裂节点。推测（待实测）：短共享前缀、频繁分叉的多轮对话场景，树结构对齐损失更小；长固定 system prompt 场景两者差距可能不大。
2. **调度与缓存联动是显式开关**：lpm = longest prefix match first，dfs-weight 偏向被多请求共享的分支。默认 fcfs 意味着「装上 SGLang 就自动 cache-aware」是误解，必须显式 `--schedule-policy lpm`（或 dfs-weight）才启用，这正是可做对照实验的干净变量。
3. **防饥饿是一等公民**：纯 longest-match-first 会饿死零命中请求（论文/社区解读都指出这一点）；源码里 shortest-prefill-first 的 aging、hrrn（最高响应比）都是给「亲和优先」加公平性下限的现成参照。这与 PACER 的保守准入是同一类问题：亲和收益必须有等待上界兜底。
4. **淘汰同为 LRU**，但树上淘汰的是无活跃引用的叶子；被运行中请求锁定的节点不能淘汰。压测时「缓存命中率」要和「等待队列构成」一起看，单看命中率会掩盖饥饿。

## 对照实验设计（待实验室服务器，bench.py 复用）

同一模型、同一组请求（共享 system prompt 2k token + 各自变量后缀，另混 20% 零共享请求），三组对照：

| 组 | 引擎/策略 | 看什么 |
|---|---|---|
| A | vLLM 默认（前缀缓存开） | TTFT、cached_tokens、零共享组 P95 等待 |
| B | SGLang `--schedule-policy fcfs` | 同上，隔离「树索引本身」的收益 |
| C | SGLang `--schedule-policy lpm` | 同上，再隔离「调度联动」的收益；重点看零共享组是否被饿、P95/P99 尾巴 |

- 变量控制：并发梯度 1/4/16/64；共享前缀长度梯度 0/512/2k/8k；每组冷启动后先预热一轮再测，冷/热分开记。
- 判定标准（预先写死，防事后挑数）：C 相对 B 的 TTFT 中位改善、且零共享组 P95 等待劣化不超过 2 倍，才算 lpm 在这个负载下划算；否则结论写「亲和优先需 aging/准入兜底」，正好接 PACER 返修的自适应兜底实验。
- 待验证问题：①lpm 在高并发下排序开销是否可见；②dfs-weight 在多分支（多个 system prompt 并存）时是否优于 lpm；③SGLang 接口是否回 cached token 数，不回就用 TTFT 差分间接估命中。

## 与 PACER 的关系（自己的推测，非官方结论）

PACER 的「前缀亲和 + 保守准入」在 SGLang 里对应 lpm/dfs-weight（亲和）+ aging/priority（兜底）的组合，但 SGLang 是单机队列内排序，PACER 是多副本路由+准入层——返修补实验可借这个对照讲清层次差异：单机亲和解决命中率，跨副本亲和还要解决负载倾斜与准入拒绝。
