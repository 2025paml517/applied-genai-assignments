"""Run one change request through the full 4-prompt pipeline (the production flow).

    python run_pipeline.py --case G03
    python run_pipeline.py --text "Deploy billing-api 4.3 to production on 2026-12-10 22:00 ..." --model gpt-oss:20b
    python run_pipeline.py --case G21 --assign cr_extractor=gpt-oss:20b,cr_readiness=gpt-oss:20b

Unlike eval/evaluate.py (each prompt scored in isolation with gold inputs), here every stage
receives the *validated* output of the previous stage. A stage whose output stays invalid after
one repair stops the pipeline, so nothing unvalidated reaches the human reviewer.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "eval"))

from evaluate import PIPELINE, clean_json_text, error_lines, load_cases, validate  # noqa: E402
from llm import load_config, make_client  # noqa: E402
from registry import PromptRegistry  # noqa: E402

OUTPUT_KEY = {"cr_extractor": "facts", "cr_classifier": "classification", "cr_readiness": "readiness",
              "cr_handoff": "handoff"}


def call_validated(client, rendered) -> tuple[dict | None, str]:
    reply = client.chat(rendered.messages, rendered.params)
    obj, exc = validate(clean_json_text(reply.text), rendered.output_model, rendered.context)
    if obj is not None:
        return obj, f"valid ({reply.latency_s:.1f}s)"
    feedback = "\n".join(f"- {line}" for line in error_lines(exc))
    retry = rendered.messages + [
        {"role": "assistant", "content": reply.text[:6000] or "(empty reply)"},
        {"role": "user", "content": "Your reply was rejected by the validator:\n" + feedback +
         "\nReturn only the corrected JSON object with every key present. No other text."},
    ]
    second = client.chat(retry, rendered.params)
    obj, exc = validate(clean_json_text(second.text), rendered.output_model, rendered.context)
    if obj is not None:
        return obj, f"valid after re-prompt ({reply.latency_s + second.latency_s:.1f}s)"
    return None, "invalid: " + "; ".join(error_lines(exc, 5))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--case", help="golden-set case id, e.g. G03")
    source.add_argument("--text", help="free-text change request")
    parser.add_argument("--model", default="qwen3:4b-instruct", help="model for every stage")
    parser.add_argument("--assign", default="", help="per-stage override, e.g. cr_readiness=gpt-oss:20b")
    args = parser.parse_args()

    registry, config = PromptRegistry(), load_config()
    assignment = {p: args.model for p in PIPELINE}
    assignment.update(dict(pair.split("=", 1) for pair in args.assign.split(",") if pair))
    if args.case:
        case = next(c for c in load_cases() if c["id"] == args.case)
        state: dict = dict(case["input"])
    else:
        state = {"request_id": "CR-99999", "submitted_by_team": "Ad-hoc", "request_text": args.text}

    clients: dict[str, object] = {}
    for prompt_id in PIPELINE:
        model = assignment[prompt_id]
        client = clients.setdefault(model, make_client(model, config))
        inputs = state if prompt_id == "cr_extractor" else {k: v for k, v in state.items()
                                                           if k in ("request_text", "facts", "classification", "readiness")}
        rendered = registry.render(prompt_id, inputs, model=model)
        obj, status = call_validated(client, rendered)
        print(f"\n=== {prompt_id}@{rendered.version} on {model}: {status}")
        if obj is None:
            print("Pipeline stopped: the output could not be validated.")
            return 1
        print(json.dumps(obj, indent=2, ensure_ascii=False))
        state[OUTPUT_KEY[prompt_id]] = obj
        if prompt_id == "cr_extractor" and not obj["is_change_request"]:
            print("\nNot a change request: routed back to the requester; no further prompts run.")
            return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
