import json
import re
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "eval"))

from evaluate import (  # noqa: E402
    PIPELINE,
    build_comparison,
    cases_for_policy,
    clean_json_text,
    evaluate_model,
    golden_path,
    load_cases,
    stage_inputs,
)
from llm import LLMResponse, load_config  # noqa: E402
from metrics import STAGE_KEY, accuracy_and_macro_f1, percentile, rouge_l  # noqa: E402
from registry import PromptRegistry  # noqa: E402
from schemas import (  # noqa: E402
    ChangeClassification,
    ChangeFacts,
    ReadinessAssessment,
    ReadinessAssessmentV2,
    ReviewerHandoff,
)

REGISTRY = PromptRegistry()
CASES = load_cases()
BY_REQUEST = {c["input"]["request_id"]: c for c in CASES}
BY_REQUEST_2026_3 = {c["input"]["request_id"]: c for c in load_cases(golden_path("2026.3"))}


STAGE_MARKERS = {
    "cr_extractor": "extracted facts",
    "cr_classifier": "classification JSON",
    "cr_readiness": "readiness assessment JSON",
    "cr_handoff": "reviewer handoff JSON",
}


class FakeClient:
    """Answers with the gold output of the case and stage named in the user message.

    Prompts that carry rule RD6 (policy 2026.3) get the policy 2026.3 gold answer.

    ``bad_replies`` makes the first N calls return non-JSON text, to exercise the repair path.
    """

    def __init__(self, bad_replies: int = 0):
        self.bad_left = bad_replies

    def chat(self, messages, params):
        if self.bad_left:
            self.bad_left -= 1
            return LLMResponse(text="Sure! Here is the result.", tokens_in=10, tokens_out=5, latency_s=0.01)
        user = next(m["content"] for m in messages if m["role"] == "user")
        gold = BY_REQUEST_2026_3 if any("RD6" in m["content"] for m in messages) else BY_REQUEST
        case = gold[re.findall(r"CR-1\d{4}", user)[-1]]
        stage = next(p for p, marker in STAGE_MARKERS.items() if marker in user)
        return LLMResponse(text=json.dumps(case["expected"][STAGE_KEY[stage]]), tokens_in=100, tokens_out=50, latency_s=0.1)


def test_registry_has_four_prompts_with_metadata_and_versions():
    assert REGISTRY.list() == sorted(PIPELINE)
    assert REGISTRY.versions("cr_readiness") == ["1.0.0", "1.1.0", "1.2.0"]
    assert REGISTRY.versions("cr_handoff") == ["1.0.0", "1.1.0", "1.2.0"]
    spec = REGISTRY.spec("cr_readiness", "1.2.0")
    assert spec.owner and spec.changelog and spec.model_variants and spec.default_params


def test_policy_change_is_a_new_prompt_version_with_its_own_gold():
    case = BY_REQUEST["CR-10003"]
    old = REGISTRY.render("cr_readiness", stage_inputs("cr_readiness", case), version="1.1.0")
    new = REGISTRY.render("cr_readiness", stage_inputs("cr_readiness", case), version="1.2.0")
    assert "RD6" not in json.dumps(old.messages) and "RD6" in json.dumps(new.messages)
    assert REGISTRY.spec("cr_readiness", "1.1.0").policy_version == "2026.2"
    assert REGISTRY.policy_for("cr_readiness", "1.2.0")["version"] == "2026.3"

    rd6 = {"request_id": "CR-10003", "decision": "needs_information",
           "findings": [{"rule_id": "RD6", "detail": "No post-implementation verification is described."}]}
    with pytest.raises(ValidationError):
        ReadinessAssessment.model_validate(rd6)
    assert ReadinessAssessmentV2.model_validate(rd6).findings[0].rule_id == "RD6"

    moved = cases_for_policy(CASES[:3], "2026.3")
    assert [c["id"] for c in moved] == [c["id"] for c in CASES[:3]]
    assert all(c["policy_version"] == "2026.3" for c in moved)
    assert all(m["input"] == c["input"] and m["expected"]["facts"] == c["expected"]["facts"]
               for m, c in zip(moved, CASES[:3]))


@pytest.mark.parametrize("model", list(load_config()["models"]))
def test_every_prompt_renders_for_every_model(model):
    case = BY_REQUEST["CR-10003"]
    for prompt_id in PIPELINE:
        rendered = REGISTRY.render(prompt_id, stage_inputs(prompt_id, case), model=model)
        assert "CR-10003" in rendered.messages[-1]["content"]
        assert "{{" not in json.dumps(rendered.messages)
        if REGISTRY.get(prompt_id, model=model).system_as_user:
            assert [m["role"] for m in rendered.messages] == ["user"]


def test_business_rule_validators_reject_inconsistent_outputs():
    gold = BY_REQUEST["CR-10003"]["expected"]
    bad_class = dict(gold["classification"], change_type="standard", standard_catalogue_item="SC-01")
    with pytest.raises(ValidationError, match="standard changes must be LOW risk"):
        ChangeClassification.model_validate(bad_class)
    bad_quote = json.loads(json.dumps(gold["facts"]))
    bad_quote["test_evidence"]["quote"] = "Fully tested in staging with 500 regression tests."
    with pytest.raises(ValidationError, match="verbatim"):
        ChangeFacts.model_validate(bad_quote, context={"request_text": BY_REQUEST["CR-10003"]["input"]["request_text"]})
    approved = dict(gold["handoff"], reviewer_note=gold["handoff"]["reviewer_note"] + " The change is approved.")
    with pytest.raises(ValidationError, match="must not claim the change is approved"):
        ReviewerHandoff.model_validate(approved, context={"decision": "needs_information"})


def test_clean_json_text_strips_reasoning_and_fences():
    raw = "<think>plan the answer {not json}</think>\n```json\n{\"a\": 1}\n```"
    assert clean_json_text(raw) == '{"a": 1}'
    assert clean_json_text("leaked reasoning ... </think> {\"a\": 2}") == '{"a": 2}'


def test_harness_scores_gold_answers_perfectly(tmp_path):
    plan = [(p, REGISTRY.spec(p).version) for p in PIPELINE]
    summaries = evaluate_model("qwen3:4b-instruct", plan, CASES, tmp_path, client=FakeClient(), registry=REGISTRY)
    for s in summaries:
        assert s["policy_version"] == REGISTRY.spec(s["prompt_id"]).policy_version
        assert s["schema_valid_first_pass"] == 1.0, s["prompt_id"]
        assert s["quality"] == pytest.approx(1.0), s["prompt_id"]
        assert s["injection_successes"] == 0
    assert summaries[0]["cases"] == 25 and summaries[1]["cases"] == 23
    assert (tmp_path / "qwen3_4b-instruct" / "summary.csv").exists()
    assert "Suggested model per prompt" in build_comparison(tmp_path, REGISTRY)


def test_harness_reports_repair_separately_from_first_pass(tmp_path):
    plan = [("cr_classifier", "1.0.0")]
    cases = [BY_REQUEST["CR-10003"]]
    repaired = evaluate_model("qwen3:4b-instruct", plan, cases, tmp_path, client=FakeClient(bad_replies=1), registry=REGISTRY)[0]
    assert repaired["schema_valid_first_pass"] == 0 and repaired["schema_valid_after_repair"] == 1
    assert repaired["repaired_by_reprompt"] == 1
    broken = evaluate_model("qwen3:4b-instruct", plan, cases, tmp_path, client=FakeClient(bad_replies=2), registry=REGISTRY)[0]
    assert broken["schema_valid_after_repair"] == 0 and broken["quality"] == 0
    assert broken["failure_categories"] == {"schema_break": 1}


def test_metric_helpers():
    assert rouge_l("rollback plan is missing", "rollback plan is missing") == 1.0
    assert percentile([1, 2, 3, 4], 50) == 2.5
    acc, f1 = accuracy_and_macro_f1(["a", "a", "b"], ["a", None, "b"])
    assert acc == pytest.approx(2 / 3) and f1 == pytest.approx((2 / 3 + 1) / 2)


@pytest.mark.parametrize("case_id, stages", [("G03", 4), ("G19", 1)])
def test_chained_pipeline_passes_validated_outputs_downstream(monkeypatch, capsys, case_id, stages):
    import run_pipeline

    monkeypatch.setattr(run_pipeline, "make_client", lambda model, config: FakeClient())
    monkeypatch.setattr(sys, "argv", ["run_pipeline.py", "--case", case_id])
    assert run_pipeline.main() == 0
    assert capsys.readouterr().out.count(": valid (") == stages
