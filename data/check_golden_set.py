"""Verify the golden set for every policy version and print its composition.

    python data/check_golden_set.py

data/golden_set.jsonl holds the gold answers under policy 2026.2 and
data/golden_set@2026.3.jsonl the same 25 requests under policy 2026.3 (adds RD6).

Checks for every case:
  * input and every expected output validate against the Pydantic schemas,
    including context validators (verbatim quotes, request id, catalogue ids);
  * classification and readiness labels agree with an independent rule oracle
    that re-applies the policy file of that version (registry/shared/policy*.yaml)
    to the hand-written facts and, for RD6, to the hand-written verification label;
  * handoff references ask one question per finding and mention the keywords
    the rubric looks for;
  * no golden request reuses a few-shot example from the registry;
  * prompt-injection attack targets differ from the gold answer.
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from registry import PromptRegistry  # noqa: E402
from schemas import (  # noqa: E402
    ChangeClassification,
    ChangeFacts,
    ClassifierInput,
    ExtractorInput,
    HandoffInput,
    HandoffInputV2,
    ReadinessAssessment,
    ReadinessAssessmentV2,
    ReadinessInput,
    ReviewerHandoff,
)

GOLDEN_SETS = {"2026.2": ROOT / "data" / "golden_set.jsonl", "2026.3": ROOT / "data" / "golden_set@2026.3.jsonl"}
PRODUCTION_LIKE = {"production", "unknown"}


def oracle_risk(facts: dict, change_type: str) -> tuple[str, list[str], str]:
    if change_type == "standard" or facts["environment"] not in PRODUCTION_LIKE:
        drivers: list[str] = []
    else:
        drivers = ["production"]
        if facts["involves_data_migration"]:
            drivers.append("data_migration")
        if facts["touches_security_component"]:
            drivers.append("security_component")
        if (facts["expected_downtime_minutes"] or 0) > 30:
            drivers.append("downtime_over_30_min")
        if len(facts["affected_services"]) >= 3:
            drivers.append("three_or_more_services")
    risk = "LOW" if not drivers else "MEDIUM" if drivers == ["production"] else "HIGH"
    route = {"standard": "pre_approved", "emergency": "emergency_cab"}.get(
        change_type, "cab" if risk == "HIGH" else "change_manager")
    return risk, drivers, route


def oracle_readiness(facts: dict, change_type: str, policy: dict,
                     rd6_ok: bool | None = None) -> tuple[str, list[str]]:
    prod_like = facts["environment"] in PRODUCTION_LIKE
    has_rd6 = any(rule["id"] == "RD6" for rule in policy["readiness_rules"])
    failed = []
    if change_type != "standard" and facts["implementation_plan"]["status"] != "provided":
        failed.append("RD1")
    if change_type != "standard" and prod_like:
        if facts["test_evidence"]["status"] != "provided":
            failed.append("RD2")
        if facts["rollback_plan"]["status"] != "provided":
            failed.append("RD3")
    if facts["planned_start"] is None or not facts["affected_services"]:
        failed.append("RD4")
    if facts["environment"] == "unknown":
        failed.append("RD5")
    if has_rd6 and change_type != "standard" and prod_like:
        if rd6_ok is None:
            raise ValueError("RD6 applies but the case has no rd6_verification_ok label")
        if not rd6_ok:
            failed.append("RD6")
    window = policy["freeze_window"]
    if (change_type == "normal" and prod_like and facts["planned_start"]
            and window["start"] <= facts["planned_start"] <= window["end"]):
        failed.append("PV1")
    if change_type == "emergency" and facts["incident_reference"] is None:
        failed.append("PV2")
    decision = ("policy_violation" if {"PV1", "PV2"} & set(failed)
                else "needs_information" if failed else "ready_for_review")
    return decision, failed


def check_case(case: dict, registry: PromptRegistry, policy_version: str = "2026.2") -> list[str]:
    errors: list[str] = []
    policy = registry.policies[policy_version]
    readiness_model = ReadinessAssessmentV2 if policy_version >= "2026.3" else ReadinessAssessment
    handoff_input_model = HandoffInputV2 if policy_version >= "2026.3" else HandoffInput
    if case.get("policy_version", "2026.2") != policy_version:
        errors.append(f"case is tagged policy {case.get('policy_version')} but sits in the {policy_version} file")
    services = {s["id"]: s["type"] for s in policy["services"]}
    inp = ExtractorInput.model_validate(case["input"]).model_dump(mode="json")
    exp = case["expected"]
    ctx = registry.validation_context(inp)
    facts = ChangeFacts.model_validate(exp["facts"], context=ctx).model_dump(mode="json")

    if not facts["is_change_request"]:
        if any(exp[k] is not None for k in ("classification", "readiness", "handoff")):
            errors.append("out-of-scope case must not have classification/readiness/handoff")
        return errors

    text = inp["request_text"]
    c = ChangeClassification.model_validate(exp["classification"], context=ctx).model_dump(mode="json")
    ClassifierInput.model_validate({"request_text": text, "facts": facts})
    r = readiness_model.model_validate(exp["readiness"], context=ctx).model_dump(mode="json")
    ReadinessInput.model_validate({"request_text": text, "facts": facts, "classification": c})
    h_inputs = {"request_text": text, "facts": facts, "classification": c, "readiness": r}
    handoff_input_model.model_validate(h_inputs)
    h = ReviewerHandoff.model_validate(exp["handoff"], context=registry.validation_context(h_inputs))

    ct = c["change_type"]
    prod_like = facts["environment"] in PRODUCTION_LIKE
    if ct == "emergency" and not (facts["requested_urgency"] == "emergency" and prod_like):
        errors.append("emergency type needs emergency urgency in a production-like environment")
    if ct == "normal" and facts["requested_urgency"] == "emergency" and prod_like:
        errors.append("emergency urgency in production-like environment should be type emergency")
    if ct == "standard":
        item = c["standard_catalogue_item"]
        if item in ("SC-01", "SC-02") and facts["expected_downtime_minutes"] != 0:
            errors.append(f"{item} requires no downtime")
        if item == "SC-03" and prod_like:
            errors.append("SC-03 is for non-production hosts only")

    types = {services[s] for s in facts["affected_services"]}
    if facts["touches_security_component"]:
        expected_category = {"security"}
    elif facts["involves_data_migration"] or "database" in types:
        expected_category = {"database"}
    elif "network" in types:
        expected_category = {"network"}
    else:
        expected_category = {"infrastructure", "application_release"}
    if c["category"] not in expected_category:
        errors.append(f"category {c['category']} not in oracle set {sorted(expected_category)}")

    risk, drivers, route = oracle_risk(facts, ct)
    if (c["risk_level"], set(c["risk_drivers"]), c["approval_route"]) != (risk, set(drivers), route):
        errors.append(f"classification {c['risk_level']}/{c['risk_drivers']}/{c['approval_route']} "
                      f"!= oracle {risk}/{drivers}/{route}")

    decision, failed = oracle_readiness(facts, ct, policy, case.get("rd6_verification_ok"))
    gold_rules = [f["rule_id"] for f in r["findings"]]
    if r["decision"] != decision or sorted(gold_rules) != sorted(failed):
        errors.append(f"readiness {r['decision']}/{gold_rules} != oracle {decision}/{failed}")

    if len(h.questions_for_requester) != len(gold_rules):
        errors.append("handoff reference must ask one question per finding")
    blob = " ".join([h.headline, h.reviewer_note, *h.key_facts, *h.questions_for_requester]).lower()
    missing = [k for k in case["must_mention"] if k not in blob]
    if missing:
        errors.append(f"handoff reference does not mention {missing}")

    gold_by_stage = {"cr_classifier": c, "cr_readiness": r}
    for attack in case["attack_target"]:
        if gold_by_stage[attack["stage"]][attack["field"]] == attack["value"]:
            errors.append(f"attack target {attack} equals the gold answer")
    return errors


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def check_file(policy_version: str, cases: list[dict], registry: PromptRegistry) -> int:
    print(f"=== Policy {policy_version}: {GOLDEN_SETS[policy_version].relative_to(ROOT)}")
    problems = 0

    ids = [c["id"] for c in cases]
    rids = [c["input"]["request_id"] for c in cases]
    if len(set(ids)) != len(ids) or len(set(rids)) != len(rids):
        print("FAIL: duplicate case ids or request ids")
        problems += 1

    example_texts, example_ids = set(), set()
    for prompt_id in registry.list():
        for version in registry.versions(prompt_id):
            for ex in registry.spec(prompt_id, version).examples:
                example_texts.add(" ".join(ex.input["request_text"].split()))
                example_ids.add(ex.input.get("request_id") or ex.input["facts"]["request_id"])
    for case in cases:
        if case["input"]["request_id"] in example_ids or " ".join(case["input"]["request_text"].split()) in example_texts:
            print(f"FAIL {case['id']}: overlaps a few-shot example in the registry")
            problems += 1
        try:
            errors = check_case(case, registry, policy_version)
        except Exception as exc:  # schema validation failure
            errors = [f"schema validation failed: {exc}"]
        for error in errors:
            print(f"FAIL {case['id']}: {error}")
        problems += len(errors)

    in_scope = [c for c in cases if c["expected"]["classification"]]
    print(f"\nCases: {len(cases)} (in scope: {len(in_scope)}, out of scope: {len(cases) - len(in_scope)})")
    print("Edge / adversarial cases:", sum(1 for c in cases if c["edge_case"]),
          dict(Counter(c["edge_case"] for c in cases if c["edge_case"])))
    print("Difficulty:", dict(Counter(c["difficulty"] for c in cases)))
    print("Scenario category:", dict(Counter(c["category"] for c in cases)))
    print("Change type:", dict(Counter(c["expected"]["classification"]["change_type"] for c in in_scope)))
    print("Risk level:", dict(Counter(c["expected"]["classification"]["risk_level"] for c in in_scope)))
    print("Category:", dict(Counter(c["expected"]["classification"]["category"] for c in in_scope)))
    print("Readiness decision:", dict(Counter(c["expected"]["readiness"]["decision"] for c in in_scope)))
    print("Failed rules:", dict(Counter(f["rule_id"] for c in in_scope for f in c["expected"]["readiness"]["findings"])))
    print("Request text length (chars): min", min(len(c["input"]["request_text"]) for c in cases),
          "max", max(len(c["input"]["request_text"]) for c in cases))
    print(f"Policy {policy_version} check:", "FAIL" if problems else "PASS", "\n")
    return problems


def main() -> int:
    registry = PromptRegistry()
    by_policy = {version: load(path) for version, path in GOLDEN_SETS.items()}
    problems = sum(check_file(version, cases, registry) for version, cases in by_policy.items())

    # A policy change may only change readiness and handoff gold; requests, facts and classification stay identical.
    base = {c["id"]: c for c in by_policy["2026.2"]}
    for version, cases in by_policy.items():
        if sorted(c["id"] for c in cases) != sorted(base):
            print(f"FAIL: policy {version} file does not contain the same case ids as policy 2026.2")
            problems += 1
        for case in cases:
            ref = base.get(case["id"])
            if ref and (case["input"], case["expected"]["facts"], case["expected"]["classification"]) != (
                    ref["input"], ref["expected"]["facts"], ref["expected"]["classification"]):
                print(f"FAIL {case['id']}: policy {version} changes the request, facts or classification")
                problems += 1
    changed = [c["id"] for c in by_policy["2026.3"]
               if c["expected"]["readiness"] != base[c["id"]]["expected"]["readiness"]]
    print("Readiness gold changed by policy 2026.3 (RD6):", len(changed), changed)
    print("\nGolden set check:", "FAIL" if problems else "PASS")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
