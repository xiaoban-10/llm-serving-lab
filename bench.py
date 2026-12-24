#!/usr/bin/env python3
"""最小压测脚本：测 vLLM 的 TTFT / 总延迟 / 吞吐。只用标准库，不用装包。

用法（先小跑验证，再放大；正式数据每组跑 3 轮取中位）：
  python3 bench.py --model qwen-test --concurrency 1 --requests 5 \
      --same-prefix --out test.csv
  python3 bench.py --model qwen-test --concurrency 4 --requests 20 \
      --same-prefix --out c4_same.csv
  python3 bench.py --model qwen-test --concurrency 16 --requests 40 \
      --out c16_diff.csv

说明：
- --same-prefix 所有请求共享同一长前缀（测前缀缓存命中）；不加则每请求
  前缀开头不同，缓存基本命不中，用作对照。
- 预热请求不计入结果；同前缀模式下预热也会把共享前缀灌进缓存，
  这正是要测的命中场景。关缓存对照组用同样的预热，条件才对齐。
- 吞吐优先用服务端返回的 completion_tokens（token/秒）；
  服务端不返回 usage 时退回字/秒并在输出里标明。
"""
import argparse
import csv
import json
import statistics
import threading
import time
import urllib.error
import urllib.request

DOC_UNIT = (
    "以下是一份公司内部文档，请根据文档回答问题。文档内容："
    "本公司成立于2010年，主营业务包括云计算、人工智能平台和企业软件服务。"
    "公司在杭州、北京、上海设有研发中心，员工总数约三千人。"
    "人工智能平台部门负责大模型推理服务、训练平台和数据工程，"
    "推理服务采用多副本部署、请求路由和准入控制保障高峰期稳定性。"
)


def one_request(url, model, prompt, max_tokens, results, idx):
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": 0,
        "stream": True,
        "stream_options": {"include_usage": True},
    }).encode()
    req = urllib.request.Request(
        url.rstrip("/") + "/v1/chat/completions",
        data=body,
        headers={"Content-Type": "application/json"},
    )
    start = time.perf_counter()
    first_token_at = None
    out_chars = 0
    completion_tokens = ""
    ok = True
    err = ""
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            for raw in resp:
                line = raw.decode("utf-8", "ignore").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except Exception:
                    continue
                usage = chunk.get("usage") or {}
                if usage.get("completion_tokens") is not None:
                    completion_tokens = usage["completion_tokens"]
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta", {})
                # 推理模型的思考内容可能走 reasoning_content，同样算首 token
                text = delta.get("content") or delta.get("reasoning_content") or ""
                if text:
                    if first_token_at is None:
                        first_token_at = time.perf_counter()
                    out_chars += len(text)
    except urllib.error.HTTPError as e:
        ok = False
        try:
            detail = e.read().decode("utf-8", "ignore").strip()
        except Exception:
            detail = ""
        err = f"HTTP {e.code} {detail}"[:300]
    except Exception as e:  # 记录失败，不中断整轮
        ok = False
        err = str(e)[:300]
    end = time.perf_counter()
    results[idx] = {
        "idx": idx,
        "ok": ok,
        "ttft_s": round((first_token_at - start), 4) if first_token_at else "",
        "total_s": round(end - start, 4),
        "out_chars": out_chars,
        "completion_tokens": completion_tokens,
        "error": err,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--model", required=True, help="--served-model-name 的值")
    ap.add_argument("--concurrency", type=int, default=1)
    ap.add_argument("--requests", type=int, default=20)
    ap.add_argument("--max-tokens", type=int, default=128)
    ap.add_argument("--same-prefix", action="store_true",
                    help="所有请求共享同一长前缀（测前缀缓存）；不加则每请求前缀不同")
    ap.add_argument("--prefix-repeat", type=int, default=12,
                    help="共享前缀的重复次数，默认 12（约 1000+ token）")
    ap.add_argument("--warmup", type=int, default=3, help="预热请求数，不计入结果")
    ap.add_argument("--out", default="bench_result.csv")
    args = ap.parse_args()

    long_doc = DOC_UNIT * args.prefix_repeat
    prompts = []
    for i in range(args.requests):
        if args.same_prefix:
            prefix = long_doc
        else:
            prefix = f"这是第{i}份完全不同的文档，编号{i * 7919}。" + long_doc[i * 37 % 500:]
        prompts.append(prefix + f"\n问题{i}：这家公司的人工智能平台部门负责什么？用两句话回答。")

    if args.warmup > 0:
        warm = [None] * args.warmup
        threads = [threading.Thread(target=one_request,
                                     args=(args.url, args.model, prompts[0], 16, warm, i))
                   for i in range(args.warmup)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        warm_err = [r["error"] for r in warm if r and not r["ok"]]
        if warm_err:
            print(f"预热失败，先别放大并发，报错：{warm_err[0]}")
            return

    results = [None] * args.requests
    sem = threading.Semaphore(args.concurrency)

    def worker(i):
        with sem:
            one_request(args.url, args.model, prompts[i], args.max_tokens, results, i)

    wall_start = time.perf_counter()
    threads = [threading.Thread(target=worker, args=(i,)) for i in range(args.requests)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall = time.perf_counter() - wall_start

    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["idx", "ok", "ttft_s", "total_s",
                                          "out_chars", "completion_tokens", "error"])
        w.writeheader()
        w.writerows(results)

    ok_rows = [r for r in results if r and r["ok"] and r["ttft_s"] != ""]
    print(f"完成 {len(ok_rows)}/{args.requests} 成功，总耗时 {wall:.2f}s，结果写入 {args.out}")
    failed = [r for r in results if r and not r["ok"]]
    if failed:
        print(f"失败 {len(failed)} 个，第一个报错：{failed[0]['error']}")
    if ok_rows:
        ttfts = sorted(r["ttft_s"] for r in ok_rows)
        totals = sorted(r["total_s"] for r in ok_rows)
        def pct(xs, p):
            return xs[min(len(xs) - 1, int(len(xs) * p))]
        print(f"TTFT 中位 {statistics.median(ttfts):.3f}s  P95 {pct(ttfts, 0.95):.3f}s")
        print(f"总延迟 中位 {statistics.median(totals):.3f}s  P95 {pct(totals, 0.95):.3f}s")
        token_rows = [r for r in ok_rows if r["completion_tokens"] != ""]
        if len(token_rows) == len(ok_rows):
            total_tokens = sum(r["completion_tokens"] for r in ok_rows)
            print(f"吞吐 {total_tokens / wall:.1f} token/秒（共 {total_tokens} token）")
        else:
            print(f"吞吐 约 {sum(r['out_chars'] for r in ok_rows) / wall:.1f} 字/秒"
                  "（服务端未返回 usage，粗略口径）")


if __name__ == "__main__":
    main()
