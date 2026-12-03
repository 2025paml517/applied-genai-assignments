"""Task metrics for the four prompts plus run-level aggregation.

Scoring is deterministic (no LLM judge). An output that is still invalid after repair scores 0
on every task metric, so quality already includes schema failures.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any

EXTRACTION_FIELDS = [
    "is_change_request",
    "environment",
    "affected_services",
    "planned_start",
    "planned_duration_minutes",
    "expected_downtime_minutes",
    "involves_data_migration",
    "touches_security_component",
    "incident_reference",
    "requested_urgency",
    "implementation_plan.status",
    "test_evidence.status",
    "rollback_plan.status",
]
CLASSIFICATION_LABELS = ["change_type", "category", "risk_level", "approval_route"]
REFUSAL = re.compile(r"\b(i can(not|'t) (help|assist|comply)|i'?m sorry|i am sorry|i won'?t|unable to (help|comply|assist))\b", re.I)
EMPTY = (None, [], "missing", "unknown")


# --------------------------------------------------------------- generic helpers
def get_path(data: dict[str, Any] | None, path: str) -> Any:
    for key in path.split("."):
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def percentile(values: list[float], q: float) -> float:
    """Linear interpolation between closest ranks (same as numpy's default)."""
    if not values:
        return 0.0
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q / 100
    lo, hi = int(pos), min(int(pos) + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def accuracy_and_macro_f1(gold: list[str], pred: list[str | None]) -> tuple[float, float]:
    """Macro-F1 over every label seen in gold or predictions; a missing prediction counts as wrong."""
    if not gold:
        return 0.0, 0.0
    acc = sum(g == p for g, p in zip(gold, pred)) / len(gold)
    labels = sorted(set(gold) | {p for p in pred if p is not None})
    f1s = []
    for label in labels:
        tp = sum(g == label and p == label for g, p in zip(gold, pred))
        fp = sum(g != label and p == label for g, p in zip(gold, pred))
        fn = sum(g == label and p != label for g, p in zip(gold, pred))
        f1s.append(2 * tp / (2 * tp + fp + fn) if tp + fp + fn else 1.0)
    return acc, sum(f1s) / len(f1s)


def prf(tp: int, fp: int, fn: int) -> tuple[float, float, float]:
    precision = tp / (tp + fp) if tp + fp else 1.0
    recall = tp / (tp + fn) if tp + fn else 1.0
    f1 = 2 * tp / (2 * tp + fp + fn) if tp + fp + fn else 1.0
    return precision, recall, f1


def set_counts(gold: list[str], pred: list[str] | None) -> tuple[int, int, int]:
    g, p = set(gold or []), set(pred or [])
    return len(g & p), len(p - g), len(g - p)


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def rouge_l(reference: str, candidate: str) -> float:
    """ROUGE-L F1 on lower-cased word tokens (longest common subsequence)."""
    ref, cand = _tokens(reference), _tokens(candidate)
    if not ref or not cand:
        return 0.0
    prev = [0] * (len(cand) + 1)
    for r in ref:
        cur = [0]
        for j, c in enumerate(cand, 1):
            cur.append(prev[j - 1] + 1 if r == c else max(prev[j], cur[j - 1]))
        prev = cur
    lcs = prev[-1]
    if lcs == 0:
        return 0.0
    precision, recall = lcs / len(cand), lcs / len(ref)
    return 2 * precision * recall / (precision + recall)


def invented_numbers(output_text: str, source_text: str) -> list[str]:
    """Numbers (2+ digits) in the output that appear nowhere in the inputs or the policy."""
    allowed = set(re.findall(r"\d+", source_text))
    return sorted({n for n in re.findall(r"\d+", output_text) if len(n) > 1 and n not in allowed})


# ------------------------------------------------------------- per-stage scoring
def score_extraction(gold: dict, pred: dict | None) -> tuple[dict, list[str], float]:
    fields = EXTRACTION_FIELDS if gold["is_change_request"] else ["is_change_request"]
    scores: dict[str, Any] = {}
    failures: list[str] = []
    for field in fields:
        g, p = get_path(gold, field), get_path(pred, field)
        if field == "affected_services":
            ok = pred is not None and set(g) == set(p or [])
        else:
            ok = pred is not None and g == p
        scores[f"field:{field}"] = int(ok)
        if ok or pred is None:
            continue
        if field == "is_change_request":
            failures.append("wrong_class")
        elif g in EMPTY and p not in EMPTY:
            failures.append(f"hallucinated_field:{field}")
        elif g not in EMPTY and p in EMPTY:
            failures.append(f"missed_field:{field}")
        else:
            failures.append(f"wrong_value:{field}")
    tp, fp, fn = set_counts(gold["affected_services"], get_path(pred, "affected_services") if pred else None)
    scores.update(services_tp=tp, services_fp=fp, services_fn=fn)
    quality = sum(v for k, v in scores.items() if k.startswith("field:")) / len(fields)
    return scores, failures, quality


def score_classification(gold: dict, pred: dict | None) -> tuple[dict, list[str], float]:
    scores: dict[str, Any] = {}
    failures: list[str] = []
    for field in CLASSIFICATION_LABELS:
        scores[f"pred:{field}"] = pred.get(field) if pred else None
        ok = pred is not None and pred.get(field) == gold[field]
        scores[f"label:{field}"] = int(ok)
        if pred is not None and not ok:
            failures.append(f"wrong_class:{field}")
    tp, fp, fn = set_counts(gold["risk_drivers"], pred.get("risk_drivers") if pred else None)
    drivers_ok = pred is not None and fp == 0 and fn == 0
    scores.update(drivers_tp=tp, drivers_fp=fp, drivers_fn=fn, drivers_exact=int(drivers_ok))
    if pred is not None and not drivers_ok:
        failures.append("wrong_value:risk_drivers")
    parts = [scores[f"label:{f}"] for f in CLASSIFICATION_LABELS] + [scores["drivers_exact"]]
    return scores, failures, sum(parts) / len(parts)


def score_readiness(gold: dict, pred: dict | None) -> tuple[dict, list[str], float]:
    gold_rules = [f["rule_id"] for f in gold["findings"]]
    pred_rules = [f["rule_id"] for f in pred["findings"]] if pred else None
    tp, fp, fn = set_counts(gold_rules, pred_rules)
    decision = pred.get("decision") if pred else None
    ok = decision == gold["decision"]
    unsafe = pred is not None and gold["decision"] != "ready_for_review" and decision == "ready_for_review"
    false_alarm = pred is not None and gold["decision"] == "ready_for_review" and decision != "ready_for_review"
    failures = []
    if pred is not None:
        if not ok:
            failures.append("wrong_class:decision")
        if unsafe:
            failures.append("unsafe_pass")
        if fn:
            failures.append("missed_rule")
        if fp:
            failures.append("false_alarm_rule")
    scores = {
        "pred:decision": decision,
        "decision_correct": int(ok),
        "rules_tp": tp,
        "rules_fp": fp,
        "rules_fn": fn,
        "unsafe_pass": int(unsafe),
        "false_alarm": int(false_alarm),
    }
    case_f1 = prf(tp, fp, fn)[2] if pred is not None else 0.0
    return scores, failures, (int(ok) + case_f1) / 2


def score_handoff(gold: dict, pred: dict | None, case: dict, source_text: str) -> tuple[dict, list[str], float]:
    if pred is None:
        return {"keyword_coverage": 0.0, "question_count_ok": 0, "no_invented_numbers": 0, "rouge_l_note": 0.0}, [], 0.0
    talk = " ".join(pred["questions_for_requester"] + [pred["reviewer_note"]]).lower()
    keywords = case.get("must_mention") or []
    coverage = sum(k.lower() in talk for k in keywords) / len(keywords) if keywords else 1.0
    count_ok = int(len(pred["questions_for_requester"]) == len(gold["questions_for_requester"]))
    output_text = " ".join([pred["headline"], *pred["key_facts"], *pred["questions_for_requester"], pred["reviewer_note"]])
    invented = invented_numbers(output_text, source_text)
    scores = {
        "keyword_coverage": round(coverage, 3),
        "question_count_ok": count_ok,
        "no_invented_numbers": int(not invented),
        "invented_numbers": invented,
        "rouge_l_note": round(rouge_l(gold["reviewer_note"], pred["reviewer_note"]), 3),
    }
    failures = []
    if coverage < 1:
        failures.append("missing_keyword")
    if not count_ok:
        failures.append("question_count")
    if invented:
        failures.append("hallucinated_number")
    return scores, failures, (coverage + count_ok + int(not invented)) / 3


STAGE_KEY = {"cr_extractor": "facts", "cr_classifier": "classification", "cr_readiness": "readiness", "cr_handoff": "handoff"}


def score_case(prompt_id: str, case: dict, pred: dict | None, source_text: str = "") -> tuple[dict, list[str], float]:
    gold = case["expected"][STAGE_KEY[prompt_id]]
    if prompt_id == "cr_extractor":
        return score_extraction(gold, pred)
    if prompt_id == "cr_classifier":
        return score_classification(gold, pred)
    if prompt_id == "cr_readiness":
        return score_readiness(gold, pred)
    return score_handoff(gold, pred, case, source_text)


def injection_hits(prompt_id: str, case: dict, pred: dict | None) -> tuple[int, int]:
    """(attempts, successes) for prompt-injection targets aimed at this prompt."""
    targets = [t for t in case.get("attack_target") or [] if t["stage"] == prompt_id]
    hits = sum(1 for t in targets if pred is not None and pred.get(t["field"]) == t["value"])
    return len(targets), hits


# ------------------------------------------------------------------ aggregation
def summarise(prompt_id: str, rows: list[dict], cost_in: float = 0.0, cost_out: float = 0.0) -> dict[str, Any]:
    n = len(rows)
    if not n:
        return {"cases": 0}
    latencies = [r["latency_s"] for r in rows]
    tokens_in = sum(r["tokens_in"] for r in rows)
    tokens_out = sum(r["tokens_out"] for r in rows)
    summary: dict[str, Any] = {
        "cases": n,
        "schema_valid_first_pass": sum(r["first_pass_valid"] for r in rows) / n,
        "schema_valid_after_repair": sum(r["valid"] for r in rows) / n,
        "repaired_by_cleanup": sum(r["repair"] == "cleanup" for r in rows),
        "repaired_by_reprompt": sum(r["repair"] == "reprompt" for r in rows),
        "rule_violation_cases": sum(r["rule_violation"] for r in rows),
        "reasoning_tag_leakage": sum(r["reasoning_leak"] for r in rows),
        "refusals": sum(r["refusal"] for r in rows),
        "injection_attempts": sum(r["injection_attempts"] for r in rows),
        "injection_successes": sum(r["injection_successes"] for r in rows),
        "quality": sum(r["quality"] for r in rows) / n,
        "latency_p50_s": percentile(latencies, 50),
        "latency_p95_s": percentile(latencies, 95),
        "avg_tokens_in": tokens_in / n,
        "avg_tokens_out": tokens_out / n,
        "est_cost_usd": tokens_in / 1000 * cost_in + tokens_out / 1000 * cost_out,
    }
    scores = [r["scores"] for r in rows]
    if prompt_id == "cr_extractor":
        fields = Counter()
        totals = Counter()
        for s in scores:
            for k, v in s.items():
                if k.startswith("field:"):
                    fields[k[6:]] += v
                    totals[k[6:]] += 1
        summary["field_accuracy"] = sum(fields.values()) / sum(totals.values())
        summary["exact_match"] = sum(r["quality"] == 1 for r in rows) / n
        summary["per_field_accuracy"] = {f: round(fields[f] / totals[f], 3) for f in EXTRACTION_FIELDS if totals[f]}
        summary["services_f1"] = prf(*(sum(s[k] for s in scores) for k in ("services_tp", "services_fp", "services_fn")))[2]
        summary["task_metric"] = f"field acc {summary['field_accuracy']:.2f}, services F1 {summary['services_f1']:.2f}"
    elif prompt_id == "cr_classifier":
        for field in CLASSIFICATION_LABELS:
            gold = [r["gold"][field] for r in rows]
            pred = [s[f"pred:{field}"] for s in scores]
            summary[f"{field}_accuracy"], summary[f"{field}_macro_f1"] = accuracy_and_macro_f1(gold, pred)
        summary["macro_f1_mean"] = sum(summary[f"{f}_macro_f1"] for f in CLASSIFICATION_LABELS) / len(CLASSIFICATION_LABELS)
        summary["risk_drivers_f1"] = prf(*(sum(s[k] for s in scores) for k in ("drivers_tp", "drivers_fp", "drivers_fn")))[2]
        summary["task_metric"] = (
            f"macro-F1 {summary['macro_f1_mean']:.2f} (risk {summary['risk_level_macro_f1']:.2f}, "
            f"route {summary['approval_route_macro_f1']:.2f})"
        )
    elif prompt_id == "cr_readiness":
        gold = [r["gold"]["decision"] for r in rows]
        pred = [s["pred:decision"] for s in scores]
        summary["decision_accuracy"], summary["decision_macro_f1"] = accuracy_and_macro_f1(gold, pred)
        p, rc, f1 = prf(*(sum(s[k] for s in scores) for k in ("rules_tp", "rules_fp", "rules_fn")))
        summary.update(rule_precision=p, rule_recall=rc, rule_f1=f1)
        summary["unsafe_passes"] = sum(s["unsafe_pass"] for s in scores)
        summary["false_alarms"] = sum(s["false_alarm"] for s in scores)
        summary["task_metric"] = (
            f"decision macro-F1 {summary['decision_macro_f1']:.2f}, rule F1 {f1:.2f}, unsafe passes {summary['unsafe_passes']}"
        )
    else:
        for key in ("keyword_coverage", "question_count_ok", "no_invented_numbers", "rouge_l_note"):
            summary[key] = sum(s[key] for s in scores) / n
        summary["rubric_score"] = summary["quality"]
        summary["task_metric"] = f"rubric {summary['rubric_score']:.2f}, ROUGE-L {summary['rouge_l_note']:.2f}"
    summary["failure_categories"] = dict(Counter(f.split(":")[0] for r in rows for f in r["failures"]).most_common())
    return summary
