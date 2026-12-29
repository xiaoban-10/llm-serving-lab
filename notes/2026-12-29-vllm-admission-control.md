# vLLM 准入控制三层上限：运行、排队、prefill 积压

日期：2026-12-29（核对当日 main 源码）
来源：vllm-project/vllm https://github.com/vllm-project/vllm （2026-12-29 GitHub 实查：99,781 星、Apache-2.0、2026-12-28 更新；免费自托管、无需 API Key，模型权重许可证另算；未装未运行）
一手材料：`vllm/config/scheduler.py`（SchedulerConfig 字段定义原文）、`vllm/exceptions.py` 的 QueueOverflowError、`tests/v1/engine/test_admission_control.py`。

## 官方事实：三个上限管三道门

| 旋钮 | 管哪道门 | 超限后果 | 默认 |
|---|---|---|---|
| `max_num_seqs` | model runner 容量（每请求 buffer、CUDA graph 捕获），兼作默认准入上限 | 请求在调度器等待 | 有默认值 |
| `max_num_active_seqs` | 调度器放进 RUNNING 的请求数（WAITING→RUNNING） | 不进 RUNNING，不直接拒绝 HTTP | None=等于 max_num_seqs；须 ≤ max_num_seqs |
| `max_num_queued_reqs` | API server 边界的在途请求（waiting+running 合计，跨该进程路由的全部 DP rank） | 新请求直接 HTTP 503，客户端可重试到别的实例 | None=无上限（队列无界） |
| `max_num_queued_tokens` | 处于 prefill 阶段请求的 prompt token 总量（跨 DP rank） | 新请求直接 HTTP 503 | None=无上限 |

要点（源码注释原文要点转述）：

1. **容量与准入解耦**：`max_num_active_seqs` 只压小 decode batch，不缩 runner/graph 容量。想测「更低运行并发是否更好」不必重配 runner。
2. **排队上限是粗粒度容量阀**：`max_num_queued_reqs` 在 API server 进程执行、跨 DP rank 计数；官方给的尺寸公式是约 `data_parallel_size * max_num_seqs + 期望队列深度`，设小了会在 per-rank 准入生效前先绑死（把能跑的请求也拒掉）。
3. **token 上限是 TTFT QoS 机制**：`max_num_queued_tokens ≈ target_TTFT × prefill_throughput`（聚合吞吐），积压会超目标时延就拒绝；计数保守——部分 prefill 的请求在离开 prefill 阶段前仍按完整 prompt_len 计。
4. **拒绝语义是 503 不是 429**：QueueOverflowError 返回 HTTP 503，意图是让负载均衡/客户端重试到别的实例；429 是「这个客户端发太多」，503 是「这台过载」。实验记录拒绝时要分清。
5. 默认无界队列：两个 queued 上限默认 None，过载时请求无限排队、时延爆炸但不报错——「不拒绝」本身就是一种准入策略，代价是已准入请求的 P95。

## 推测（待实验验证，不当结论）

- 对小显存单卡，`max_num_active_seqs` 压低可能保住 ITL 但掉吞吐，拐点与 KV 容量相关。
- `max_num_queued_tokens` 按公式设值时，保守计数会让实际拒绝比公式预期更早，长 prompt 负载下尤其明显。

## 实验设计（接 experiments/admission-control.md）

固定模型/版本/负载（总请求固定、到达速率两档：刚打满、明显过载），四组对照，只动准入层：

- A 无界排队（默认）：两 queued 上限 None
- B 请求数阀：`max_num_queued_reqs = max_num_seqs + 队列深度(8/16 两档)`
- C token 阀：`max_num_queued_tokens = 目标 TTFT × 实测 prefill 吞吐`（先测吞吐再定值，记录公式输入）
- D 运行并发阀：`max_num_active_seqs` 取 max_num_seqs 的 1/2、1/4（runner 容量不变）

指标：已准入请求 TTFT 中位数/P95、ITL、吞吐 req/s、503 拒绝率、拒绝发生的时刻分布。
预写判定：过载档下 B/C 若能把已准入 P95 压回接近打满档水平、且拒绝率可接受（先定阈值再跑），则「早拒绝保已准入」成立；D 若 ITL 改善但吞吐等比掉，则只是时延-吞吐换位不是净收益。
注意：bench.py 需记录 HTTP 状态码区分 503 拒绝与超时；重试策略固定（不重试或固定退避），否则拒绝率被重试污染。

## 与 PACER 的关系

PACER 的保守准入是调度层策略；vLLM 这三层是引擎/API 层机制。返修时可对照：亲和调度决定「去哪台」，准入上限决定「这台收不收」，两层正交；token 阀的 TTFT 公式与 llm-d 的 TTFT 闸门（2026-12-28 笔记）同构，都是用时延预算反推准入门槛。
