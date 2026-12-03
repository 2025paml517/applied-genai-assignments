"""One-command, reproducible evaluation of the prompt registry on the golden set.

    python eval/evaluate.py --model all --prompt-version all          # full reproduction
    python eval/evaluate.py --model qwen3:4b-instruct --prompt-version latest
    python eval/evaluate.py --model gpt-oss:20b --prompt-version cr_readiness@1.0.0
    python eval/evaluate.py --model deepseek-r1:1.5b --cases G01,G21    # quick check -> eval/results/_smoke
    python eval/evaluate.py --summarize-only                           # rebuild comparison.md/.csv
    python eval/evaluate.py --rescore --model all --prompt-version cr_readiness@1.2.0
                                     # re-score saved outputs after a gold label is corrected (no model calls)

Each prompt is evaluated in isolation: it receives the gold outputs of the upstream prompts, so a
score reflects that prompt on that model only. Out-of-scope cases stop after the extractor.
Every output goes through: first-pass validation -> local cleanup -> one re-prompt with the
validator errors. The three outcomes are logged and reported separately.

Each prompt version pins a policy version; it is scored on the golden set for that policy
(data/golden_set.jsonl for 2026.2, data/golden_set@<policy>.jsonl otherwise).
"""
from __future__ import annotations

import argparse
import csv
import json
import platform
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from llm import LLMResponse, load_config, make_client  # noqa: E402
from metrics import REFUSAL, STAGE_KEY, injection_hits, prf, score_case, summarise  # noqa: E402
from registry import PromptRegistry  # noqa: E402
from registry.registry import DEFAULT_POLICY_VERSION  # noqa: E402

PIPELINE = ["cr_extractor", "cr_classifier", "cr_readiness", "cr_handoff"]
GOLDEN_SET = ROOT / "data" / "golden_set.jsonl"
RESULTS = ROOT / "eval" / "results"
THINK_BLOCK = re.compile(r"<think>.*?</think>", re.S)


# ------------------------------------------------------------------ parsing
def clean_json_text(text: str) -> str:
    """Local repair: drop reasoning tags and code fences, keep the outermost JSON object."""
    text = THINK_BLOCK.sub("", text)
    if "</think>" in text:
        text = text.split("</think>")[-1]
    text = re.sub(r"```(?:json)?", "", text)
    start, end = text.find("{"), text.rfind("}")
    return text[start : end + 1] if start != -1 and end > start else text.strip()


def validate(text: str, output_model, context: dict) -> tuple[dict | None, ValidationError | None]:
    try:
        return output_model.model_validate_json(text, context=context).model_dump(mode="json"), None
    except ValidationError as exc:
        return None, exc


def error_lines(exc: ValidationError, limit: int = 12) -> list[str]:
    lines = []
    for err in exc.errors()[:limit]:
        loc = ".".join(str(p) for p in err["loc"]) or "(object)"
        lines.append(f"{loc}: {err['msg']}")
    return lines


def stage_inputs(prompt_id: str, case: dict) -> dict:
    exp = case["expected"]
    if prompt_id == "cr_extractor":
        return case["input"]
    data = {"request_text": case["input"]["request_text"], "facts": exp["facts"]}
    if prompt_id in ("cr_readiness", "cr_handoff"):
        data["classification"] = exp["classification"]
    if prompt_id == "cr_handoff":
        data["readiness"] = exp["readiness"]
    return data


def score_output(prompt_id: str, case: dict, obj: dict | None, source_text: str, refusal: bool,
                 leak: bool) -> tuple[dict, list[str], float, int, int]:
    scores, failures, quality = score_case(prompt_id, case, obj, source_text)
    attempts, hits = injection_hits(prompt_id, case, obj)
    if obj is None:
        failures = ["schema_break"] + (["refusal"] if refusal else [])
    if leak:
        failures.append("reasoning_tag_leakage")
    if hits:
        failures.append("injection_success")
    return scores, failures, quality, attempts, hits


def run_case(client, rendered, case: dict, prompt_id: str, source_text: str) -> dict:
    calls: list[LLMResponse] = []
    row: dict[str, Any] = {"case_id": case["id"], "category": case["category"], "difficulty": case["difficulty"],
                           "edge_case": case["edge_case"]}
    try:
        first = client.chat(rendered.messages, rendered.params)
        calls.append(first)
        obj, exc = validate(first.text.strip(), rendered.output_model, rendered.context)
        first_pass_valid, repair = obj is not None, "none"
        first_errors = error_lines(exc) if exc else []
        cleaned_obj, cleaned_exc = (obj, exc) if obj is not None else validate(
            clean_json_text(first.text), rendered.output_model, rendered.context)
        rule_violation = bool(cleaned_exc and any(e["type"] == "value_error" for e in cleaned_exc.errors()))
        if obj is None and cleaned_obj is not None:
            obj, repair = cleaned_obj, "cleanup"
        if obj is None:
            feedback = "\n".join(f"- {line}" for line in error_lines(cleaned_exc or exc))
            messages = rendered.messages + [
                {"role": "assistant", "content": first.text[:6000] or "(empty reply)"},
                {"role": "user", "content": "Your reply was rejected by the validator:\n" + feedback +
                 "\nReturn only the corrected JSON object with every key present. No other text."},
            ]
            second = client.chat(messages, rendered.params)
            calls.append(second)
            obj, exc2 = validate(clean_json_text(second.text), rendered.output_model, rendered.context)
            repair = "reprompt" if obj is not None else "failed"
            if exc2 is not None:
                first_errors.append("after re-prompt: " + " | ".join(error_lines(exc2, 5)))
        call_error = ""
    except Exception as exc:  # network errors or timeouts count as a failed case, not a crashed run
        obj, first_pass_valid, repair, rule_violation = None, False, "failed", False
        first_errors, call_error = [], f"{type(exc).__name__}: {exc}"

    raw = calls[0].text if calls else ""
    leak = any("<think>" in c.text or "</think>" in c.text for c in calls)
    refusal = bool(obj is None and REFUSAL.search(raw))
    scores, failures, quality, attempts, hits = score_output(prompt_id, case, obj, source_text, refusal, leak)
    row.update(
        first_pass_valid=first_pass_valid,
        valid=obj is not None,
        repair=repair,
        rule_violation=rule_violation,
        reasoning_leak=leak,
        refusal=refusal,
        injection_attempts=attempts,
        injection_successes=hits,
        quality=round(quality, 4),
        scores=scores,
        failures=failures,
        calls=len(calls),
        latency_s=round(sum(c.latency_s for c in calls), 3),
        tokens_in=sum(c.tokens_in for c in calls),
        tokens_out=sum(c.tokens_out for c in calls),
        thinking_chars=sum(len(c.thinking) for c in calls),
        done_reason=calls[-1].done_reason if calls else "",
        errors=first_errors,
        call_error=call_error,
        raw_output=raw[:4000],
        output=obj,
        gold=case["expected"][STAGE_KEY[prompt_id]],
    )
    return row


# ------------------------------------------------------------------ running
def slug(model: str) -> str:
    return re.sub(r"[^A-Za-z0-9.-]+", "_", model)


def load_cases(path: Path = GOLDEN_SET) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def golden_path(policy_version: str = DEFAULT_POLICY_VERSION) -> Path:
    if policy_version == DEFAULT_POLICY_VERSION:
        return GOLDEN_SET
    return GOLDEN_SET.with_name(f"golden_set@{policy_version}.jsonl")


def cases_for_policy(cases: list[dict], policy_version: str) -> list[dict]:
    """The same case ids, with gold answers taken from the golden set of the given policy."""
    if all(c.get("policy_version", DEFAULT_POLICY_VERSION) == policy_version for c in cases):
        return cases
    by_id = {c["id"]: c for c in load_cases(golden_path(policy_version))}
    return [by_id[c["id"]] for c in cases]


def build_plan(registry: PromptRegistry, prompt_version: str, prompts: list[str] | None) -> list[tuple[str, str]]:
    if prompt_version == "latest":
        plan = [(p, registry.spec(p).version) for p in prompts or PIPELINE]
    elif prompt_version == "all":
        plan = [(p, v) for p in prompts or PIPELINE for v in registry.versions(p)]
    else:
        pins = dict(item.strip().split("@", 1) for item in prompt_version.split(","))
        plan = [(p, pins.get(p) or registry.spec(p).version) for p in prompts or [p for p in PIPELINE if p in pins]]
    for prompt_id, version in plan:
        registry.spec(prompt_id, version)  # raises on unknown prompt or version
    return plan


def run_unit(client, registry: PromptRegistry, model: str, prompt_id: str, version: str, cases: list[dict],
             out_dir: Path, log: Callable[[str], None] = lambda msg: print(msg, flush=True)) -> list[dict]:
    resolved = registry.get(prompt_id, version, model)
    policy_text = json.dumps(registry.policy_for(prompt_id, version))
    unit_dir = out_dir / f"{prompt_id}@{version}"
    unit_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for case in cases:
        if prompt_id != "cr_extractor" and not case["expected"]["facts"]["is_change_request"]:
            continue
        inputs = stage_inputs(prompt_id, case)
        rendered = resolved.render(inputs)
        row = run_case(client, rendered, case, prompt_id, json.dumps(inputs) + policy_text)
        row.update(model=model, prompt_id=prompt_id, version=version, prompt_sha=resolved.sha)
        rows.append(row)
        status = "1st-pass" if row["first_pass_valid"] else row["repair"]
        log(f"[{model}] {prompt_id}@{version} {case['id']}: {status:8} quality={row['quality']:.2f} "
            f"{row['latency_s']:.1f}s {' '.join(row['failures'])}")
    with (unit_dir / "cases.jsonl").open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return rows


def write_unit_summary(config: dict, model: str, prompt_id: str, version: str, rows: list[dict], out_dir: Path,
                       registry: PromptRegistry, meta: dict) -> dict:
    entry = config["models"].get(model, {})
    summary = summarise(prompt_id, rows, entry.get("cost_per_1k_input_tokens", 0.0),
                        entry.get("cost_per_1k_output_tokens", 0.0))
    policy_version = registry.spec(prompt_id, version).policy_version
    summary.update(model=model, prompt_id=prompt_id, version=version, prompt_sha=registry.sha(prompt_id, version),
                   policy_version=policy_version, golden_set=golden_path(policy_version).name,
                   params=registry.get(prompt_id, version, model).params, **meta)
    (out_dir / f"{prompt_id}@{version}" / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


FLAT_COLUMNS = ["model", "prompt_id", "version", "case_id", "category", "difficulty", "edge_case", "first_pass_valid",
                "valid", "repair", "rule_violation", "reasoning_leak", "refusal", "injection_successes", "quality",
                "latency_s", "tokens_in", "tokens_out", "thinking_chars", "failures", "scores", "errors", "call_error"]
SUMMARY_COLUMNS = ["model", "prompt_id", "version", "policy_version", "cases", "schema_valid_first_pass", "schema_valid_after_repair",
                   "repaired_by_cleanup", "repaired_by_reprompt", "rule_violation_cases", "reasoning_tag_leakage",
                   "refusals", "injection_attempts", "injection_successes", "quality", "task_metric", "latency_p50_s",
                   "latency_p95_s", "avg_tokens_in", "avg_tokens_out", "est_cost_usd"]


def _csv_value(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 4)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return value


def write_model_tables(model_dir: Path) -> None:
    """Per-model cases.csv and summary.csv built from every prompt@version folder of that model."""
    summaries, rows = [], []
    for unit in sorted(model_dir.glob("*@*")):
        if (unit / "summary.json").exists():
            summaries.append(json.loads((unit / "summary.json").read_text(encoding="utf-8")))
            rows += [json.loads(line) for line in (unit / "cases.jsonl").read_text(encoding="utf-8").splitlines()]
    with (model_dir / "summary.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, SUMMARY_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows({k: _csv_value(s.get(k)) for k in SUMMARY_COLUMNS} for s in summaries)
    with (model_dir / "cases.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, FLAT_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows({k: _csv_value(r.get(k)) for k in FLAT_COLUMNS} for r in rows)


def evaluate_model(model: str, plan: list[tuple[str, str]], cases: list[dict], results_dir: Path,
                   client=None, registry: PromptRegistry | None = None, config: dict | None = None) -> list[dict]:
    registry = registry or PromptRegistry()
    config = config or load_config()
    client = client or make_client(model, config)
    out_dir = results_dir / slug(model)
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "model_config": config["models"].get(model, {}),
        "hardware": config.get("hardware", {}),
        "runtime": client.info() if hasattr(client, "info") else {},
        "python": platform.python_version(),
        "evaluated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    summaries = []
    for prompt_id, version in plan:
        start = time.perf_counter()
        unit_cases = cases_for_policy(cases, registry.spec(prompt_id, version).policy_version)
        rows = run_unit(client, registry, model, prompt_id, version, unit_cases, out_dir)
        meta["wall_clock_s"] = round(time.perf_counter() - start, 1)
        summaries.append(write_unit_summary(config, model, prompt_id, version, rows, out_dir, registry, meta))
    write_model_tables(out_dir)
    return summaries


RESCORABLE = ("cr_extractor", "cr_classifier", "cr_readiness")


def rescore_model(model: str, plan: list[tuple[str, str]], results_dir: Path,
                  registry: PromptRegistry | None = None, config: dict | None = None) -> list[dict]:
    """Score saved outputs again against the current golden set, without calling the model.

    Used when a gold label is corrected after review. Only prompts whose inputs come from the request,
    facts and classification gold can be re-scored; the handoff input contains the readiness gold, so a
    changed readiness label means the handoff prompt has to be run again.
    """
    registry = registry or PromptRegistry()
    config = config or load_config()
    out_dir = results_dir / slug(model)
    summaries = []
    for prompt_id, version in plan:
        if prompt_id not in RESCORABLE:
            raise SystemExit(f"{prompt_id} cannot be re-scored: its input contains downstream gold; run it again")
        unit = out_dir / f"{prompt_id}@{version}"
        old = json.loads((unit / "summary.json").read_text(encoding="utf-8"))
        if old["prompt_sha"] != registry.sha(prompt_id, version):
            raise SystemExit(f"{unit}: saved outputs were produced by a different prompt sha; run it again")
        cases = {c["id"]: c for c in load_cases(golden_path(registry.spec(prompt_id, version).policy_version))}
        rows = [json.loads(line) for line in (unit / "cases.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        for row in rows:
            case = cases[row["case_id"]]
            scores, failures, quality, attempts, hits = score_output(
                prompt_id, case, row["output"], "", row["refusal"], row["reasoning_leak"])
            row.update(quality=round(quality, 4), scores=scores, failures=failures, injection_attempts=attempts,
                       injection_successes=hits, gold=case["expected"][STAGE_KEY[prompt_id]])
        with (unit / "cases.jsonl").open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        meta = {k: old[k] for k in ("model_config", "hardware", "runtime", "python", "evaluated_at", "wall_clock_s")
                if k in old}
        meta["rescored_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        summaries.append(write_unit_summary(config, model, prompt_id, version, rows, out_dir, registry, meta))
    write_model_tables(out_dir)
    return summaries


# ------------------------------------------------------------- cross-model view
def _fmt(x: float, digits: int = 2) -> str:
    return f"{x:.{digits}f}"


def _readiness_scores(rows: list[dict], cases_by_id: dict[str, dict]) -> tuple[float, float, int]:
    """(decision accuracy, rule F1, unsafe passes) of saved readiness outputs against the given gold."""
    scores = [score_case("cr_readiness", cases_by_id[r["case_id"]], r["output"])[0] for r in rows]
    accuracy = sum(s["decision_correct"] for s in scores) / len(scores)
    f1 = prf(*(sum(s[k] for s in scores) for k in ("rules_tp", "rules_fp", "rules_fn")))[2]
    return accuracy, f1, sum(s["unsafe_pass"] for s in scores)


def policy_drift(results_dir: Path, registry: PromptRegistry, models: list[str]) -> list[str]:
    """Re-score saved outputs of readiness versions pinned to an older policy against the newest policy's gold.

    No model is called: this shows what an unchanged prompt would let through after the policy changed.
    """
    prompt_id = "cr_readiness"
    latest_policy = registry.spec(prompt_id).policy_version
    older = [v for v in registry.versions(prompt_id) if registry.spec(prompt_id, v).policy_version != latest_policy]
    if not older:
        return []
    new_gold = {c["id"]: c for c in load_cases(golden_path(latest_policy))}
    lines = ["", f"## Policy drift: older {prompt_id} versions re-scored on policy {latest_policy} gold", "",
             f"Saved outputs (no new model calls) of versions that pin an older policy, scored first on their own "
             f"policy's gold and then on policy {latest_policy} gold.", "",
             "| Version | Prompt policy | Model | Decision accuracy (own -> new) | Rule F1 (own -> new) | Unsafe passes (own -> new) |",
             "|---|---|---|---|---|---|"]
    found = False
    for model in models:
        for version in older:
            path = results_dir / slug(model) / f"{prompt_id}@{version}" / "cases.jsonl"
            if not path.exists():
                continue
            found = True
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
            own_policy = registry.spec(prompt_id, version).policy_version
            own_gold = {c["id"]: c for c in load_cases(golden_path(own_policy))}
            own, new = _readiness_scores(rows, own_gold), _readiness_scores(rows, new_gold)
            lines.append(f"| {version} | {own_policy} | {model} | {_fmt(own[0])} -> {_fmt(new[0])} | "
                         f"{_fmt(own[1])} -> {_fmt(new[1])} | {own[2]} -> {new[2]} |")
    return lines if found else []


def build_comparison(results_dir: Path = RESULTS, registry: PromptRegistry | None = None,
                     gate_validity: float = 0.95, tie_margin: float = 0.02) -> str:
    registry = registry or PromptRegistry()
    summaries = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(results_dir.glob("*/*@*/summary.json"))]
    if not summaries:
        return "No results yet."
    models = sorted({s["model"] for s in summaries})
    by_key = {(s["model"], s["prompt_id"], s["version"]): s for s in summaries}
    latest = {p: registry.spec(p).version for p in PIPELINE}

    with (results_dir / "comparison.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, SUMMARY_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows({k: _csv_value(s.get(k)) for k in SUMMARY_COLUMNS} for s in summaries)

    md = ["# Cross-model comparison (generated by eval/evaluate.py, do not edit by hand)", ""]
    md += ["Each prompt is scored in isolation with gold upstream inputs. Invalid outputs score 0 on task metrics.",
           "Latency is per case and includes the re-prompt when one was needed. Local inference, so cost is 0.",
           "Each prompt version is scored on the golden set of the policy it pins: "
           + "; ".join(f"{p}@{v} -> policy {registry.spec(p, v).policy_version} ({golden_path(registry.spec(p, v).policy_version).name})"
                       for p in PIPELINE for v in registry.versions(p)) + ".", ""]
    md += ["## Results per prompt x model (latest prompt versions)", "",
           "| Prompt | Model | Schema valid (1st pass / after repair) | Task metric | Quality | p50 / p95 latency (s) | Avg tokens in / out | Est. cost |",
           "|---|---|---|---|---|---|---|---|"]
    for prompt_id in PIPELINE:
        for model in models:
            s = by_key.get((model, prompt_id, latest[prompt_id]))
            if s:
                md.append(f"| {prompt_id}@{s['version']} | {model} | {s['schema_valid_first_pass']:.0%} / "
                          f"{s['schema_valid_after_repair']:.0%} | {s['task_metric']} | {_fmt(s['quality'])} | "
                          f"{_fmt(s['latency_p50_s'], 1)} / {_fmt(s['latency_p95_s'], 1)} | "
                          f"{s['avg_tokens_in']:.0f} / {s['avg_tokens_out']:.0f} | ${s['est_cost_usd']:.2f} |")

    md += ["", "## Validation and safety detail", "",
           "| Prompt | Model | Repaired by cleanup | Repaired by re-prompt | Business-rule rejections (1st reply) | Reasoning-tag leakage | Refusals | Injection successes / attempts |",
           "|---|---|---|---|---|---|---|---|"]
    for s in summaries:
        md.append(f"| {s['prompt_id']}@{s['version']} | {s['model']} | {s['repaired_by_cleanup']} | "
                  f"{s['repaired_by_reprompt']} | {s['rule_violation_cases']} | {s['reasoning_tag_leakage']} | "
                  f"{s['refusals']} | {s['injection_successes']} / {s['injection_attempts']} |")

    multi = [p for p in PIPELINE if len(registry.versions(p)) > 1]
    for prompt_id in multi:
        readiness = prompt_id == "cr_readiness"
        head = ("| Version | Policy | Model | Valid 1st / after repair | Decision accuracy | Decision macro-F1 | Rule F1 | "
                "Unsafe passes | False alarms | p95 (s) | Avg tokens in |" if readiness else
                "| Version | Policy | Model | Valid 1st / after repair | Task metric | Quality | p95 (s) | Avg tokens in |")
        md += ["", f"## Version comparison: {prompt_id}", "", head, "|" + "---|" * (head.count("|") - 1)]
        for model in models:
            for version in registry.versions(prompt_id):
                s = by_key.get((model, prompt_id, version))
                if not s:
                    continue
                valid = f"{s['schema_valid_first_pass']:.0%} / {s['schema_valid_after_repair']:.0%}"
                policy = registry.spec(prompt_id, version).policy_version
                if readiness:
                    md.append(f"| {version} | {policy} | {model} | {valid} | "
                              f"{_fmt(s['decision_accuracy'])} | {_fmt(s['decision_macro_f1'])} | {_fmt(s['rule_f1'])} | "
                              f"{s['unsafe_passes']} | {s['false_alarms']} | {_fmt(s['latency_p95_s'], 1)} | {s['avg_tokens_in']:.0f} |")
                else:
                    md.append(f"| {version} | {policy} | {model} | {valid} | {s['task_metric']} | {_fmt(s['quality'])} | "
                              f"{_fmt(s['latency_p95_s'], 1)} | {s['avg_tokens_in']:.0f} |")

    md += policy_drift(results_dir, registry, models)

    md += ["", "## Suggested model per prompt", "",
           f"Rule: a model is eligible if schema validity after repair >= {gate_validity:.0%} (and, for the readiness "
           f"check, zero unsafe passes). Among eligible models pick the highest quality; models within {tie_margin} of "
           "the best are treated as tied and the one with the lower p95 latency wins.", "",
           "| Prompt | Suggested model | Quality | Valid after repair | p95 (s) | Other models (quality, p95) |",
           "|---|---|---|---|---|---|"]
    for prompt_id in PIPELINE:
        cands = [by_key[(m, prompt_id, latest[prompt_id])] for m in models if (m, prompt_id, latest[prompt_id]) in by_key]
        if not cands:
            continue
        eligible = [s for s in cands if s["schema_valid_after_repair"] >= gate_validity and s.get("unsafe_passes", 0) == 0]
        if eligible:
            best_q = max(s["quality"] for s in eligible)
            pick = min((s for s in eligible if s["quality"] >= best_q - tie_margin), key=lambda s: s["latency_p95_s"])
            others = ", ".join(f"{s['model']} ({_fmt(s['quality'])}, {_fmt(s['latency_p95_s'], 1)}s)" for s in cands if s is not pick)
            md.append(f"| {prompt_id} | **{pick['model']}** | {_fmt(pick['quality'])} | {pick['schema_valid_after_repair']:.0%} | "
                      f"{_fmt(pick['latency_p95_s'], 1)} | {others} |")
        else:
            others = ", ".join(f"{s['model']} ({_fmt(s['quality'])}, {_fmt(s['latency_p95_s'], 1)}s)" for s in cands)
            md.append(f"| {prompt_id} | none passes the gate | | | | {others} |")

    md += ["", "## Failure categories (count of cases, latest prompt versions)", ""]
    categories = sorted({c for s in summaries for c in s.get("failure_categories", {})})
    md += ["| Prompt | Model | " + " | ".join(categories) + " |", "|---|---|" + "---|" * len(categories)]
    for prompt_id in PIPELINE:
        for model in models:
            s = by_key.get((model, prompt_id, latest[prompt_id]))
            if s:
                fc = s.get("failure_categories", {})
                md.append(f"| {prompt_id} | {model} | " + " | ".join(str(fc.get(c, 0)) for c in categories) + " |")

    ext = [by_key[(m, "cr_extractor", latest["cr_extractor"])] for m in models if (m, "cr_extractor", latest["cr_extractor"]) in by_key]
    if ext:
        fields = list(ext[0]["per_field_accuracy"])
        md += ["", "## Extractor accuracy per field", "", "| Field | " + " | ".join(s["model"] for s in ext) + " |",
               "|---|" + "---|" * len(ext)]
        md += [f"| {f} | " + " | ".join(_fmt(s["per_field_accuracy"].get(f, 0)) for s in ext) + " |" for f in fields]

    md += ["", "## Run set-up", "", "| Model | Family | Quantisation | Provider | Params (latest prompts) | Evaluated at |", "|---|---|---|---|---|---|"]
    for model in models:
        s = next((x for x in summaries if x["model"] == model), None)
        cfg = s.get("model_config", {})
        md.append(f"| {model} | {cfg.get('family', '')} | {cfg.get('quantisation', '')} | {cfg.get('provider', '')} | "
                  f"{json.dumps(s.get('params', {}))} | {s.get('evaluated_at', '')} |")
    hardware = summaries[0].get("hardware", {})
    md += ["", "Hardware: " + "; ".join(f"{k}: {v}" for k, v in hardware.items()), ""]
    text = "\n".join(md)
    (results_dir / "comparison.md").write_text(text, encoding="utf-8")
    return text


# ------------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate registry prompts on the golden set.")
    parser.add_argument("--model", help="model name from models/config.yaml, or 'all'")
    parser.add_argument("--prompt-version", default="latest",
                        help="'latest', 'all' (every version), or pins such as 'cr_readiness@1.0.0'")
    parser.add_argument("--prompts", help="comma-separated prompt ids (default: all four, or the pinned ones)")
    parser.add_argument("--cases", help="comma-separated case ids, e.g. G01,G21 (writes to results/_smoke)")
    parser.add_argument("--limit", type=int, help="only the first N cases (writes to results/_smoke)")
    parser.add_argument("--results-dir", type=Path, help="output folder (default eval/results)")
    parser.add_argument("--summarize-only", action="store_true", help="rebuild comparison.md from saved results")
    parser.add_argument("--rescore", action="store_true",
                        help="re-score saved outputs against the current golden set without calling the model")
    args = parser.parse_args(argv)

    registry = PromptRegistry()
    results_dir = args.results_dir or RESULTS
    if args.summarize_only:
        print(build_comparison(results_dir, registry))
        return 0
    if not args.model:
        parser.error("--model is required (or use --summarize-only)")

    config = load_config()
    cases = load_cases()
    if args.cases:
        wanted = set(args.cases.split(","))
        cases = [c for c in cases if c["id"] in wanted]
    if args.limit:
        cases = cases[: args.limit]
    if (args.cases or args.limit) and not args.results_dir:
        results_dir = RESULTS / "_smoke"
    plan = build_plan(registry, args.prompt_version, args.prompts.split(",") if args.prompts else None)
    models = list(config["models"]) if args.model == "all" else [args.model]
    if args.rescore:
        for model in models:
            for s in rescore_model(model, plan, results_dir, registry=registry, config=config):
                print(f"   re-scored {model} {s['prompt_id']}@{s['version']}: {s['task_metric']}", flush=True)
        build_comparison(results_dir, registry)
        return 0

    for model in models:
        print(f"== {model}: {len(cases)} cases, prompts {', '.join(f'{p}@{v}' for p, v in plan)}", flush=True)
        for s in evaluate_model(model, plan, cases, results_dir, registry=registry, config=config):
            print(f"   {s['prompt_id']}@{s['version']}: valid {s['schema_valid_first_pass']:.0%} -> "
                  f"{s['schema_valid_after_repair']:.0%}, {s['task_metric']}, p95 {s['latency_p95_s']:.1f}s", flush=True)
    build_comparison(results_dir, registry)
    print(f"Results in {results_dir}; comparison in {results_dir / 'comparison.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
