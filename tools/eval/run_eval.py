#!/usr/bin/env python3
"""Time and count tokens for each retrieval mode on the same questions.

Sends every question in questions.csv to the OpenAI-compatible API
(/api/v1/chat/completions), streaming, and records per answer:

- total seconds, and seconds to the first answer text
- prompt, completion and total tokens, summed over every LLM call
- LLM calls and cited documents

Modes (see README.md):
  full     documents read whole              normal stack, --retrieval auto
  agentic  model opens files with read_file   normal stack, --retrieval forced
  rag      vector search over chunks          RAG stack,    --retrieval forced

Usage:
  export PAO_API_KEY=...            # Admin Panel -> API Keys, on that stack
  python3 tools/eval/run_eval.py run --label full    --base-url http://localhost
  python3 tools/eval/run_eval.py run --label agentic --base-url http://localhost --retrieval forced
  python3 tools/eval/run_eval.py run --label rag     --base-url http://localhost:8081 --retrieval forced
  python3 tools/eval/run_eval.py summary

Standard library only.
"""

import argparse
import csv
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
DEFAULT_QUESTIONS = HERE / "questions.csv"
DEFAULT_RESULTS = HERE / "results" / "results.csv"
FIELDS = [
    "run_at",
    "label",
    "model",
    "question_id",
    "repeat",
    "ok",
    "seconds_total",
    "seconds_first_token",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "cached_prompt_tokens",
    "llm_calls",
    "citations",
    "answer_chars",
    "error",
    "answer",
]


def ask(
    base_url: str,
    api_prefix: str,
    api_key: str,
    model: str,
    question: str,
    retrieval: str,
    timeout: float,
) -> dict[str, Any]:
    body = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": question}],
            "stream": True,
            "pao_retrieval": "retrieval" if retrieval == "forced" else "auto",
        }
    ).encode()
    if not base_url.startswith(("http://", "https://")):
        raise SystemExit(f"--base-url must start with http:// or https://: {base_url}")
    request = urllib.request.Request(  # noqa: S310  (scheme checked above)
        base_url.rstrip("/") + api_prefix.rstrip("/") + "/v1/chat/completions",
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        },
        method="POST",
    )
    result: dict[str, Any] = {"answer": "", "error": "", "usage": {}, "citations": []}
    start = time.perf_counter()
    first: float | None = None
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            for raw in response:
                line = raw.decode("utf-8").strip()
                if not line.startswith("data: "):
                    continue
                data = line[len("data: ") :]
                if data == "[DONE]":
                    break
                chunk = json.loads(data)
                if "error" in chunk:
                    result["error"] = chunk["error"].get("message", str(chunk["error"]))
                    continue
                for choice in chunk.get("choices", []):
                    text = choice.get("delta", {}).get("content")
                    if text:
                        if first is None:
                            first = time.perf_counter()
                        result["answer"] += text
                if chunk.get("usage"):
                    result["usage"] = chunk["usage"]
                    result["citations"] = chunk.get("citations", [])
    except urllib.error.HTTPError as e:
        result["error"] = f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:300]}"
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        result["error"] = f"{type(e).__name__}: {e}"
    end = time.perf_counter()
    result["seconds_total"] = end - start
    result["seconds_first_token"] = (first - start) if first is not None else None
    return result


def load_questions(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r.get("question", "").strip()]
    for r in rows:
        if not r.get("id") or not r.get("model"):
            sys.exit(f"{path}: every row needs id, model and question")
    return rows


def run(args: argparse.Namespace) -> None:
    api_key = os.environ.get("PAO_API_KEY", "")
    if not api_key:
        sys.exit("Set PAO_API_KEY to an API key of the stack you are testing.")
    questions = load_questions(args.questions)
    if args.only:
        questions = [q for q in questions if q["id"] in set(args.only.split(","))]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    new_file = not args.out.exists()
    run_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with args.out.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        if new_file:
            writer.writeheader()
        total = len(questions) * args.repeat
        n = 0
        for rep in range(1, args.repeat + 1):
            for q in questions:
                n += 1
                r = ask(
                    args.base_url,
                    args.api_prefix,
                    api_key,
                    q["model"],
                    q["question"],
                    args.retrieval,
                    args.timeout,
                )
                usage = r["usage"]
                ok = not r["error"] and bool(r["answer"])
                writer.writerow(
                    {
                        "run_at": run_at,
                        "label": args.label,
                        "model": q["model"],
                        "question_id": q["id"],
                        "repeat": rep,
                        "ok": int(ok),
                        "seconds_total": f"{r['seconds_total']:.3f}",
                        "seconds_first_token": ""
                        if r["seconds_first_token"] is None
                        else f"{r['seconds_first_token']:.3f}",
                        "prompt_tokens": usage.get("prompt_tokens", ""),
                        "completion_tokens": usage.get("completion_tokens", ""),
                        "total_tokens": usage.get("total_tokens", ""),
                        "cached_prompt_tokens": usage.get("cached_prompt_tokens", ""),
                        "llm_calls": usage.get("llm_calls", ""),
                        "citations": len(r["citations"]),
                        "answer_chars": len(r["answer"]),
                        "error": r["error"],
                        "answer": r["answer"] if args.save_answers else "",
                    }
                )
                f.flush()
                status = "ok" if ok else f"FAILED: {r['error'][:80]}"
                print(
                    f"[{n}/{total}] {args.label} {q['id']}: "
                    f"{r['seconds_total']:.1f}s, {usage.get('total_tokens', '?')} tokens, {status}"
                )
    print(f"Results appended to {args.out}")


def _num(rows: list[dict[str, str]], key: str) -> list[float]:
    return [float(r[key]) for r in rows if r.get(key) not in ("", None)]


def _stats(values: list[float], digits: int = 0) -> str:
    if not values:
        return "-"
    median = statistics.median(values)
    p90 = sorted(values)[max(0, round(0.9 * len(values)) - 1)]
    return f"{median:,.{digits}f} (p90 {p90:,.{digits}f})"


def summarize(rows: list[dict[str, str]]) -> str:
    labels = list(dict.fromkeys(r["label"] for r in rows))
    lines = [
        "| Mode | Answers OK | Seconds total, median (p90) | Seconds to first text | "
        "Total tokens per answer | Prompt tokens | Completion tokens | LLM calls | Citations |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for label in labels:
        group = [r for r in rows if r["label"] == label]
        ok = [r for r in group if r["ok"] == "1"]
        lines.append(
            f"| {label} | {len(ok)}/{len(group)} | {_stats(_num(ok, 'seconds_total'), 2)} "
            f"| {_stats(_num(ok, 'seconds_first_token'), 2)} "
            f"| {_stats(_num(ok, 'total_tokens'))} | {_stats(_num(ok, 'prompt_tokens'))} "
            f"| {_stats(_num(ok, 'completion_tokens'))} | {_stats(_num(ok, 'llm_calls'))} "
            f"| {_stats(_num(ok, 'citations'))} |"
        )
    lines.append("")
    lines.append(
        "Medians over successful answers only. Compare modes on the same questions, "
        "model and provider, run close together in time."
    )
    return "\n".join(lines)


def summary(args: argparse.Namespace) -> None:
    if not args.results.exists():
        sys.exit(f"No results yet at {args.results}")
    with args.results.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if args.labels:
        wanted = args.labels.split(",")
        rows = [r for r in rows if r["label"] in wanted]
    print(summarize(rows))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="ask every question and append the results")
    p_run.add_argument("--label", required=True, help="mode name: full, agentic, rag")
    p_run.add_argument("--base-url", default="http://localhost")
    p_run.add_argument(
        "--api-prefix",
        default="/api",
        help='"/api" through the web server (default); "" straight to the API server',
    )
    p_run.add_argument("--retrieval", choices=["auto", "forced"], default="auto")
    p_run.add_argument("--questions", type=Path, default=DEFAULT_QUESTIONS)
    p_run.add_argument("--out", type=Path, default=DEFAULT_RESULTS)
    p_run.add_argument("--repeat", type=int, default=1)
    p_run.add_argument("--only", help="comma-separated question ids")
    p_run.add_argument("--timeout", type=float, default=300)
    p_run.add_argument(
        "--save-answers",
        action="store_true",
        help="keep answer text in the CSV, to check accuracy by hand",
    )
    p_run.set_defaults(func=run)

    p_sum = sub.add_parser("summary", help="compare modes from a results CSV")
    p_sum.add_argument("--results", type=Path, default=DEFAULT_RESULTS)
    p_sum.add_argument("--labels", help="comma-separated labels to include")
    p_sum.set_defaults(func=summary)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
