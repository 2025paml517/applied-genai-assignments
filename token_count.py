"""Count prompt tokens with a target-model tokenizer and check the brief's limits.

    python token_count.py                  # Qwen3 tokenizer (default target model)
    python token_count.py --tokenizer Qwen/Qwen3-4B-Instruct-2507

The counted text is the static part of each prompt: the fully rendered system
message (policy, rules, examples, output schema) plus the user template before
request data is inserted. Writes eval/results/token_counts.csv.
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
from pathlib import Path

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

from tokenizers import Tokenizer  # noqa: E402

from registry import PromptRegistry  # noqa: E402

ROOT = Path(__file__).resolve().parent
MIN_PER_PROMPT = 500
MIN_TOTAL = 4000


def gpt_oss_counter():
    try:
        import tiktoken

        encoding = tiktoken.get_encoding("o200k_harmony")
        return lambda text: len(encoding.encode(text, disallowed_special=()))
    except Exception:  # tokenizer not available offline / older tiktoken
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tokenizer", default="Qwen/Qwen3-4B-Instruct-2507", help="Hugging Face tokenizer id")
    args = parser.parse_args()

    tokenizer = Tokenizer.from_pretrained(args.tokenizer)
    count_gpt_oss = gpt_oss_counter()
    registry = PromptRegistry()
    rows = []
    for prompt_id in registry.list():
        latest = registry.versions(prompt_id)[-1]
        for version in registry.versions(prompt_id):
            prompt = registry.get(prompt_id, version)
            text = prompt.system_text() + "\n\n" + prompt.spec.template.user
            rows.append({
                "prompt_id": prompt_id,
                "version": version,
                "is_latest": version == latest,
                "characters": len(text),
                "tokens_target": len(tokenizer.encode(text).ids),
                "tokens_gpt_oss_o200k": count_gpt_oss(text) if count_gpt_oss else "",
            })

    latest_rows = [r for r in rows if r["is_latest"]]
    total = sum(r["tokens_target"] for r in latest_rows)
    print(f"Tokenizer: {args.tokenizer}")
    print(f"{'prompt':<14} {'version':<8} {'latest':<7} {'tokens':>7} {'gpt-oss':>8}")
    for r in rows:
        print(f"{r['prompt_id']:<14} {r['version']:<8} {str(r['is_latest']):<7} {r['tokens_target']:>7} {r['tokens_gpt_oss_o200k']!s:>8}")
    print(f"Total over latest versions of {len(latest_rows)} prompts: {total} tokens")

    out = ROOT / "eval" / "results" / "token_counts.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(f"Wrote {out.relative_to(ROOT)}")

    problems = [f"{r['prompt_id']}@{r['version']} has {r['tokens_target']} < {MIN_PER_PROMPT} tokens"
                for r in rows if r["tokens_target"] < MIN_PER_PROMPT]
    if len(latest_rows) < 4:
        problems.append("fewer than 4 prompts")
    if total < MIN_TOTAL:
        problems.append(f"total {total} < {MIN_TOTAL} tokens")
    for problem in problems:
        print("FAIL:", problem)
    print("Token requirements:", "FAIL" if problems else "PASS")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
