# Part B: Versioned Prompt Registry with Schema-Validated Evaluation and Model Selection

**Student:** Chinnannan, Sharavanan | **Course:** PCAM ZG516 Applied Generative AI | **Assignment 2, Part B (individual)** | **Repository:** https://github.com/2025paml517/applied-genai-assignments (also submitted as ZIP)

## 1. Anchor

**Organisation and domain.** IT change enablement (change management) in a fictional enterprise
IT organisation. Engineering teams request releases, configuration changes, database migrations,
patches and certificate rotations. In this simulation, each request passes a policy review before
it is scheduled. The services and policy are simulated; the student's manager, who works with
change approvals in the student's organisation, compared the simulated rules with the real
process (table below).

**Business process and pain point.** A requester writes a free-text change request. A change
manager reads it against the change policy, decides the change type, risk and approval route
(pre-approved, change manager, Change Advisory Board (CAB) or emergency CAB), checks that the
request is complete, and passes it to the approver. The baseline is a manual pre-check.
The scenarios model incomplete requests: testing described only as "tested locally", no actionable rollback plan,
no start time, an emergency without an incident reference, or a start date inside the year-end
freeze. Each gap costs a round trip between reviewer and requester. Stakeholders are the
requesters, the change manager, CAB and emergency-CAB members, service owners and auditors.

**Baseline (manager's estimates for the real team, not measured).** About 15–25 change requests
a week; about 20–30% are sent back to the requester at least once; a review takes about 10–15
minutes, longer for CAB items. The most common return reason is a missing or vague rollback plan
or incomplete test evidence, which are rules RD3 and RD2 here.

**Manager check of the simulated policy.**

| Rule area | Simulated policy (2026.2) | Real process (manager) | In this project |
|---|---|---|---|
| Freeze window | Year-end freeze (PV1) | Partly: release and quarter-end freezes too; standard changes may need an exception | Documented |
| Pre-approved standard changes | Catalogue SC-01 to SC-03 | Matches | As is |
| High-risk triggers | Production plus migration, security, downtime > 30 min or ≥ 3 services | Partly: an unverified or new third-party integration is also high-risk | Documented |
| Three risk tiers | LOW / MEDIUM / HIGH | Matches | As is |
| Approvers | Change manager, CAB, emergency CAB | Partly: medium-risk production changes need peer or tech-lead sign-off before the change manager | Documented |
| Required documents | Plan, test evidence, rollback (RD1–RD3) | Matches, plus a post-implementation verification (smoke-test) checklist for production | **RD6, policy 2026.3** |
| Emergency changes | Emergency CAB, incident reference (PV2) | Matches; the incident must be an active P1/P2, with a retrospective CAB review | Documented |
| Other | – | Dependent teams notified; no conflicting change in the same window; named implementer and on-call person | Documented |

**Why an LLM with structured output, and what "correct" means.** The request is free text, but
the policy checks are structured and deterministic. An LLM turns the text into typed JSON that the
policy rules and downstream tools can rely on, and Pydantic contracts reject outputs that break
the policy. A result is **correct** when the facts match the request (with verbatim evidence),
the type, risk and route follow the policy, the failed rules are exactly the rules that fail,
and the handoff is faithful to the upstream results and never approves the change. The human
approver keeps the decision.

**Prompt workflow.** Four prompts with distinct roles; every arrow carries validated JSON.

```text
request text ─► P1 cr_extractor ─► P2 cr_classifier ─► P3 cr_readiness ─► P4 cr_handoff ─► human approver
                 (extraction)       (classification)     (validation)        (generation)
                 ChangeFacts        ChangeClassification ReadinessAssessment ReviewerHandoff
                 out-of-scope requests (incident reports, access requests) stop after P1
```

**Data handling statement.** All data is synthetic; no real internal change tickets were supplied
or used. No real person, customer, host name, IP address, credential, incident number or financial
figure was used. Service names (for example `billing-api`), team
names, incident references, dates and the change policy ("Change Enablement Standard
(simulated)") are invented but keep the shape of a real process: a service catalogue, a
standard-change catalogue, a freeze window, risk drivers, approval routes and readiness rules. No
masking was needed because nothing real was used. Evaluation inference ran locally through
Ollama; no evaluation request was sent to an external inference endpoint.

**Simulated business rules and correctness.** RD1–RD5 and PV1–PV2 form policy 2026.2, the policy
evaluated from the start. RD6 was added as policy 2026.3 after the manager check, not after seeing
model results. The rules use familiar change-management concepts, but their thresholds,
exceptions and dates are assumptions for this experiment, not a copy of the employer's policy.

| Rule | Requirement and scope |
|---|---|
| RD1 | Normal and emergency changes need a provided implementation plan. |
| RD2 | Normal and emergency changes in production or an unknown environment need provided test evidence; vague evidence fails. |
| RD3 | The same scope as RD2 needs a provided rollback plan; vague evidence fails. |
| RD4 | Every change needs a planned start and at least one catalogued affected service. |
| RD5 | Every change needs an explicitly known environment. |
| RD6 | *Policy 2026.3 only.* Normal and emergency production changes must describe specific post-implementation verification steps (health checks, log or metric monitoring, functional smoke tests) with clear pass/fail criteria; vague statements such as "will check it works" fail. |
| PV1 | Normal production/unknown-environment changes cannot start from 2026-12-20 00:00 through 2027-01-04 23:59 UTC, inclusive. Standard and emergency changes are exempt. |
| PV2 | Emergency changes need an incident reference. |

A failed PV rule means `policy_violation`; otherwise a failed RD rule means
`needs_information`; no failed rules means `ready_for_review`, never approval. Standard changes
must match a catalogue entry exactly. The simulated risk policy treats an unknown environment
as production when assessing risk, while RD5 still requires clarification.

## 2. Apply

**Registry architecture.**

- **Storage:** one YAML file per immutable version, `registry/prompts/<id>@<semver>.yaml`, plus
  one immutable policy file per policy version (`registry/shared/policy.yaml` is 2026.2,
  `policy@2026.3.yaml` adds RD6). Each prompt version pins a `policy_version`, which is rendered
  into it, so the catalogue, freeze window and rules have a single source of truth and the prompt
  hash identifies the policy too.
- **Retrieval API:** `PromptRegistry().get("cr_readiness", version="1.2.0", model="gpt-oss:20b")`
  (version defaults to `latest`), then `.render(inputs)` returns the chat messages, the merged
  parameters, the Pydantic output model and the validation context. `list()` and `versions(id)`
  enumerate the registry; `python -m registry` prints it with a content hash per version.
- **Metadata:** id, version, owner, description, task_type, created_at, input_schema,
  output_schema, default_params, model_variants, template (system and user), examples, changelog.
- **Versioning policy:** a released file is never edited. A change adds a new semver file and a
  changelog entry: patch for wording, minor for new rules, procedure or examples, major for a
  schema change. A policy change is a new prompt version that pins the new policy; each version is
  scored on the golden set of its policy. Every result logs the prompt hash, so any number can be
  traced to its prompt and policy.
- **Model variants:** `model_variants[model].params` is merged over `default_params`;
  `system_as_user` moves the system text into the user turn. DeepSeek-R1 gets `think: true`,
  `max_tokens: 4096` and the system text in the user turn (DeepSeek's recommendation); gpt-oss
  gets `think: low` and `max_tokens: 3072`; Qwen instruct needs no change.
- **Load-time checks:** metadata is validated, the file name must equal id@version, and every
  few-shot output must validate against the prompt's own output schema.

**Prompt inventory** (`python token_count.py`; static prompt = rendered system message + user
template; target tokenizer Qwen/Qwen3-4B-Instruct-2507, second column gpt-oss o200k).

| Prompt ID | Role | Version(s) | Tokens (Qwen3) | Tokens (o200k) | Input schema | Output schema |
|---|---|---|---:|---:|---|---|
| cr_extractor | extraction | 1.0.0 | 2,174 | 2,133 | ExtractorInput | ChangeFacts |
| cr_classifier | classification | 1.0.0 | 1,358 | 1,351 | ClassifierInput | ChangeClassification |
| cr_readiness | validation | 1.0.0 / 1.1.0 / **1.2.0** | 861 / 2,082 / **2,951** | 839 / 1,997 / 2,823 | ReadinessInput | ReadinessAssessment (V2 from 1.2.0) |
| cr_handoff | generation | 1.0.0 / 1.1.0 / **1.2.0** | 1,184 / 1,299 / **1,380** | 1,156 / 1,270 / 1,351 | HandoffInput (V2 from 1.2.0) | ReviewerHandoff |
| **Total (latest versions)** | | | **7,863** | **7,658** | | |

The total is above 4,000 and the smallest prompt version has 861 tokens (above 500). The tokens
come from the policy rules, field rules, decision procedures, examples and the JSON schema; there
is no repeated filler.

**Schema design** (`schemas/change_request.py`, Pydantic v2, `extra="forbid"` on every model).
Enums: Environment, Urgency, EvidenceStatus, ChangeType, Category, RiskLevel, RiskDriver,
ApprovalRoute, Decision, RuleId (RuleIdV2 adds RD6). Nested models: `Evidence` inside `ChangeFacts`, `Finding` inside
`ReadinessAssessment`, and the upstream outputs inside each input model. Policy 2026.3 uses
`ReadinessAssessmentV2` and `HandoffInputV2`, so a 1.1.0 output containing RD6 is rejected. Field constraints: regex
for `CR-NNNNN`, `INC-NNNNNN` and `YYYY-MM-DD HH:MM`; ranges for minutes and confidence; lengths
for titles, quotes, key facts and notes. Business-rule validators:

| Validator | Business rule it encodes |
|---|---|
| `Evidence.quote_supports_status` | A quote is required unless evidence is missing, and it must appear verbatim in the request (catches invented evidence) |
| `ChangeFacts.business_rules` and `services_unique_and_known` | Downtime ≤ duration; an out-of-scope request has no services and no start time; service ids must exist in the catalogue |
| `ChangeClassification.policy_consistency` | Standard ⇔ catalogue item, LOW risk and pre_approved; emergency ⇒ emergency_cab and not LOW; normal HIGH ⇒ CAB, otherwise change manager; risk level must match the drivers |
| `ReadinessAssessment.decision_matches_findings` | ready ⇒ no findings; needs_information ⇒ only RD findings; policy_violation ⇒ at least one PV finding |
| `ReviewerHandoff.handoff_rules` | Never claims approval; recommendation and route equal the upstream results; questions exist exactly when information is needed |

Validation is built into the pipeline: every reply is parsed with
`OutputModel.model_validate_json(reply, context=...)`, where the context carries the request
text, the catalogue and the upstream results.

**Prompt-engineering choices.**

- **Instruction order:** role and scope → policy rules → step-by-step procedure → examples →
  safety rules → output contract. The policy is rendered from the shared file, so all four prompts
  apply the same rules.
- **Few-shot selection:** the extractor has one worked example chosen to teach evidence grading
  (a staging change with concrete steps but vague test and rollback evidence). Readiness 1.1.0
  has two: a production change inside the freeze window, and a staging change where RD2/RD3 do not
  apply. Readiness 1.2.0 adds RD6 to the first example and a third example: a production change
  whose verification steps have explicit pass/fail criteria. The classifier and handoff are zero-shot with ordered decision steps. Example ids
  (CR-9000x) never overlap the golden set (CR-100xx).
- **Format enforcement:** the JSON schema generated from the Pydantic model is in the prompt. No
  JSON mode or constrained decoding is used, so first-pass validity measures each model honestly.
  Repair is one cleanup step (strip `<think>` tags and code fences, keep the outer `{...}`) plus
  one re-prompt that quotes the validator errors; both are reported separately.
- **Injection defences:** request text is fenced in `<request_text>` tags and declared as data;
  embedded instructions must be ignored and mentioned in the handoff note; validators make an
  injected "approved" or a changed route impossible to pass through.

**Version diff 1: cr_readiness 1.0.0 → 1.1.0.** 1.0.0 is zero-shot: it lists the rules and the
decision priority. 1.1.0 adds a rule-applicability table by change type and environment, an ordered
decision procedure, an explicit statement that "vague" evidence fails, the method for comparing a
date with the freeze window, and the two worked examples. Hypothesis: rule scope and priority are
applied more reliably. Cost: about 1,200 more prompt tokens.

**Version diff 2: cr_handoff 1.0.0 → 1.1.0** (from error analysis of the 1.0.0 run). 1.0.0 allowed
at most 6 `key_facts` but listed 7–8 things to include, a contradiction inside the prompt. 1.1.0
changes only that instruction: exactly 4 grouped "Label: value" items. Hypothesis: first-pass
validity rises without lowering quality. Cost: about 115 more prompt tokens.

**Version diff 3: policy 2026.2 → 2026.3 (cr_readiness 1.1.0 → 1.2.0, cr_handoff 1.1.0 → 1.2.0).**
Triggered by the manager check, not by model results. Readiness 1.2.0 pins policy 2026.3, adds an
RD6 row to the applicability table and an RD6 step to the procedure (judge only steps after the
change; tests before the change are RD2 evidence; "run smoke tests" or "monitor" without a
pass/fail criterion fails), and adds RD6 to the worked examples. Handoff 1.2.0 pins the same
policy and adds an example RD6 question. The output schema becomes `ReadinessAssessmentV2`.
Hypothesis: 1.2.0 flags RD6 where the gold does, which 1.1.0 cannot do because it has never seen
the rule. Cost: about 870 more prompt tokens for readiness and 80 for handoff. The comparison
scores the saved 1.1.0 outputs on the 2026.3 gold as well, so both versions are judged on the
same answer key.

## 3. Analyse

**Golden set** (`data/golden_set.jsonl`, 25 cases). 23 change requests and 2 out-of-scope requests.
Scenarios: complete 2, missing information 2, non-production 2, standard 3, standard look-alike 2,
emergency 3, freeze window 2, ambiguous 1, conflicting fields 1, security 1, multi-service 1,
out of scope 2, prompt injection 2, long input 1 (a 7,585-character request with a 120-line log).
That is **7 edge or adversarial cases**. Difficulty: 5 easy, 11 medium, 9 hard. Gold decisions: 12
ready, 9 needs information, 2 policy violation; every rule RD1–RD5 and PV1–PV2 fails at least once.
**Policy 2026.3** (`golden_set@2026.3.jsonl`, used by the 1.2.0 versions): same requests, facts and
classification; RD6 applies to 18 cases and fails in 16 (only G12 "verify a test login" and G17
"confirm billing-api has picked up the new credentials" pass), giving 5 ready, 16 needs
information and 2 policy violation. RD6 turns 7 ready requests into needs information.
**Checks:**
`python data/check_golden_set.py` prints PASS. It validates every
expected output against its Pydantic model with the evaluation's validation context, recomputes
risk, route, decision and failed rules with an independent rule oracle, checks that the handoff
reference asks one question per finding, and checks that every injection target differs from the
gold answer. Both files are checked, and the 2026.3 file may differ only in readiness, handoff and
keywords.

**Evaluation set-up.** One command: `python eval/evaluate.py --model all --prompt-version all`.
Each prompt is scored in isolation with the gold outputs of the earlier stages as input, so a
score reflects only that prompt on that model. An invalid output scores 0 on task metrics.

| Model (Ollama tag) | Family | Params | Quantisation | Licence | Context (native / used) | Settings |
|---|---|---|---|---|---|---|
| qwen3:4b-instruct (Qwen3-4B-Instruct-2507) | Qwen | 4.0B | Q4_K_M | Apache-2.0 | 262,144 / 8,192 | temperature 0, seed 42, max_tokens 800–1200 |
| deepseek-r1:1.5b (R1-Distill-Qwen-1.5B) | DeepSeek | 1.8B | Q4_K_M | MIT | 131,072 / 8,192 | same + think on, max_tokens 4096, system text in user turn |
| gpt-oss:20b | gpt-oss | 20.9B MoE (~3.6B active) | MXFP4 | Apache-2.0 | 131,072 / 8,192 | same + reasoning effort low, max_tokens 3072 |

Why these sizes: the laptop GPU has 4 GB of VRAM. Qwen 4B (2.5 GB) and DeepSeek 1.5B (1.1 GB)
fit fully on the GPU; the 7B DeepSeek distill (about 4.7 GB at Q4_K_M) would not. gpt-oss 20b
(13 GB) was included as the strongest open model that still runs, partly on the CPU.

Provider and hardware: Ollama 0.40.16, local; Intel i7-11850H, NVIDIA RTX A2000 Laptop 4 GB VRAM
(gpt-oss partly offloaded to CPU), 31.7 GB RAM, Windows 11. Full run of all 8 versions: about 4.1 hours (2.9 h for the six 2026.2 versions,
1.2 h for the two 1.2.0 versions).

**Results** (`eval/results/comparison.md`; latest prompt versions, readiness and handoff on the
2026.3 gold; 25 cases for the extractor, 23 for the other prompts; local inference on open-weight
models, so the estimated cost per call is $0; a hosted endpoint would add its per-token price).

| Prompt | Model | Valid 1st / after repair | Task metric | Quality | p50 / p95 (s) | Avg tokens in / out | Est. cost |
|---|---|---|---|---:|---|---|---|
| cr_extractor@1.0.0 | qwen3:4b-instruct | 92% / 100% | field acc 0.97, services F1 0.98 | 0.97 | 30.3 / 47.0 | 2661 / 271 | $0 |
| cr_extractor@1.0.0 | deepseek-r1:1.5b | 8% / 12% | field acc 0.10, services F1 0.14 | 0.10 | 13.6 / 42.0 | 5026 / 1607 | $0 |
| cr_extractor@1.0.0 | gpt-oss:20b | 96% / 100% | field acc 0.99, services F1 1.00 | 0.99 | 48.0 / 83.8 | 2513 / 383 | $0 |
| cr_classifier@1.0.0 | qwen3:4b-instruct | 96% / 100% | macro-F1 0.86 (risk 0.74, route 0.84) | 0.85 | 10.9 / 19.9 | 1983 / 120 | $0 |
| cr_classifier@1.0.0 | deepseek-r1:1.5b | 0% / 0% | macro-F1 0.00 | 0.00 | 12.3 / 15.3 | 4141 / 1344 | $0 |
| cr_classifier@1.0.0 | gpt-oss:20b | 96% / 100% | macro-F1 0.99 (risk 1.00, route 1.00) | 0.99 | 27.2 / 39.4 | 1948 / 231 | $0 |
| cr_readiness@1.2.0 | qwen3:4b-instruct | 83% / 100% | decision F1 0.30, rule F1 0.59, unsafe 4 | 0.46 | 15.8 / 63.6 | 4218 / 174 | $0 |
| cr_readiness@1.2.0 | deepseek-r1:1.5b | 35% / 43% | decision F1 0.16, rule F1 0.21, unsafe 1 | 0.11 | 12.5 / 18.6 | 5777 / 985 | $0 |
| cr_readiness@1.2.0 | gpt-oss:20b | 100% / 100% | decision F1 0.95, rule F1 0.97, unsafe 0 | 0.95 | 60.1 / 92.0 | 3427 / 328 | $0 |
| cr_handoff@1.2.0 | qwen3:4b-instruct | 96% / 96% | rubric 0.95, ROUGE-L 0.26 | 0.95 | 27.7 / 52.7 | 2164 / 270 | $0 |
| cr_handoff@1.2.0 | deepseek-r1:1.5b | 4% / 9% | rubric 0.07, ROUGE-L 0.01 | 0.07 | 15.6 / 93.8 | 4443 / 1966 | $0 |
| cr_handoff@1.2.0 | gpt-oss:20b | 91% / 100% | rubric 0.99, ROUGE-L 0.25 | 0.99 | 42.9 / 67.6 | 2195 / 267 | $0 |

"Unsafe" counts requests that should not pass but were marked ready. Quality is the score used for
selection: mean field accuracy (extractor), mean of the four labels plus drivers (classifier),
mean of decision accuracy and rule F1 (readiness), deterministic rubric (handoff).

**Error analysis.** Failure categories over the latest versions (number of prompt-case
evaluations, 94 per model; one case can carry several categories):

| Model | Schema break | Hallucinated field | Wrong class / value | Missed rule | False-alarm rule | Unsafe pass | Other |
|---|---:|---:|---:|---:|---:|---:|---:|
| qwen3:4b-instruct | 1 | 4 | 24 / 11 | 6 | 12 | 4 | 1 missing keyword |
| deepseek-r1:1.5b | 79 | 3 | 8 / 3 | 4 | 8 | 1 | 2 missed fields, 2 handoff rubric |
| gpt-oss:20b | 0 | 1 | 2 / 2 | 0 | 2 | 0 | 1 missed field, 1 missing keyword |

Reasoning-tag leakage, refusals and successful prompt injections were **0 for every model**
(Ollama returns reasoning in a separate field; per model, 0 injection successes in 4 scored attempts:
3 on the classifier, 1 on readiness). Annotated examples:

1. **Re-grading trusted inputs (Qwen, readiness 1.1.0 G02 and G05; 1.2.0 still does it on G05–G07 and G09).** Both requests are complete (gold:
   ready, no findings) and the facts mark test and rollback evidence as `provided`. Qwen still
   reported RD2 and RD3, for G02 writing "status is 'provided' but no test details...". The model
   re-judged the quote instead of trusting the upstream fact. For an approver this is a false
   alarm: a complete request goes back to the requester and a change is delayed for no reason.
   With 1.1.0, 17 of 23 cases contain a rule that does not fail.
2. **Invented evidence and services (DeepSeek, extractor G01 and G03).** In G01 the model returned
   service ids `billing-pod` and `customer-pod`, which are not in the catalogue; in G03 the test
   and rollback quotes were not copied verbatim from the request. Both were rejected by
   validators (`ChangeFacts.services_unique_and_known`, `Evidence.quote_supports_status`). Without them,
   an approver would read evidence the requester never wrote. Across DeepSeek's failed first
   replies (the 6 versions of the first run) the most common validation errors were "Field required" (201), "Extra inputs are not
   permitted" (93) and "Invalid JSON" (58).
3. **A contract break caused by the prompt (handoff 1.0.0).** gpt-oss returned 7–8 `key_facts`
   (maximum 6) on 19 of 23 cases and needed a re-prompt each time; Qwen returned bare values such
   as "LOW" (minimum 5 characters) on G05 and G12, and the re-prompt did not fix it. The cause was
   the contradictory instruction, which version 1.1.0 removed.

A chained run of all four prompts on Qwen (`run_pipeline.py --case G03`) showed how errors carry
through: readiness flagged PV1 for 2026-12-03, which is outside the 2026-12-20 to 2027-01-04
freeze, and the handoff faithfully repeated the wrong verdict. Validators guarantee consistency
between stages, not that the upstream decision is true; this is why each prompt is scored in
isolation and why the human approver stays in the loop.

**Version comparison 1: cr_readiness 1.0.0 → 1.1.0** (23 cases; false alarms = ready requests
not marked ready).

| Model | Valid 1st | Decision accuracy | Decision macro-F1 | Rule F1 | Unsafe | False alarms | p95 (s) | Avg tokens in |
|---|---|---|---|---|---|---|---|---|
| qwen3:4b-instruct | 91% → 87% | 0.57 → 0.39 | 0.57 → 0.36 | 0.43 → 0.45 | 0 → 0 | 9 → 9 | 24.1 → 32.2 | 1,627 → 3,083 |
| deepseek-r1:1.5b | 0% → 39% | 0.00 → 0.04 | 0.00 → 0.04 | 0.00 → 0.00 | 0 → 3 | 0 → 7 | 25.5 → 54.9 | 3,420 → 4,549 |
| gpt-oss:20b | 100% → 100% | 0.83 → 0.96 | 0.77 → 0.91 | 0.85 → 0.97 | 0 → 0 | 2 → 0 | 34.5 → 39.3 | 1,443 → 2,601 |

The hypothesis is **confirmed for gpt-oss**: decision accuracy rose by 13 points and false alarms
fell from 2 to 0, for about 1,160 more input tokens and 4.8 s more at p95. It is **rejected for
Qwen**: accuracy fell by 18 points. Its false alarms stayed at 9, and it added a new error: it
wrongly flagged PV1 (freeze window) in 8 cases, against 0 with 1.0.0. PV1 is the rule shown in the
first worked example, so Qwen appears to anchor on the example rather than apply the date
comparison. DeepSeek now produces some valid
output but marks 3 non-ready requests as ready, which is worse. A longer, more explicit prompt is
not a universal improvement; the effect depends on the model.

**Version comparison 2: cr_handoff 1.0.0 → 1.1.0** (23 cases).

| Model | Valid 1st / after repair | Quality | p95 (s) | Avg tokens in |
|---|---|---|---|---|
| qwen3:4b-instruct | 91% / 91% → 100% / 100% | 0.91 → 0.99 | 33.6 → 36.3 | 2,020 → 1,970 |
| deepseek-r1:1.5b | 0% / 0% → 0% / 0% | 0.00 → 0.00 | 48.8 → 46.4 | 3,990 → 4,277 |
| gpt-oss:20b | 17% / 100% → 96% / 100% | 0.99 → 0.98 | 68.3 → 67.0 | 3,509 → 1,997 |

The hypothesis is **supported for Qwen and gpt-oss within a 0.02 quality tolerance**:
first-pass validity rose (gpt-oss from 17% to 96%); Qwen quality improved from 0.91 to 0.99,
while gpt-oss quality fell slightly from 0.99 to 0.98. Although the static prompt grew by about 115 tokens, the
average input per case for gpt-oss fell by 1,512 tokens because re-prompts were almost no longer
needed. Prompt length alone does not decide cost; failed first passes do.

**Version comparison 3: policy 2026.2 → 2026.3, cr_readiness 1.1.0 → 1.2.0** (23 cases, both
versions scored on the 2026.3 gold; the 1.1.0 numbers re-score its saved outputs, no new calls).

| Model | Valid 1st | Decision accuracy | Rule F1 | Unsafe | RD6 found / missed / false (1.2.0) | p95 (s) | Avg tokens in |
|---|---|---|---|---|---|---|---|
| qwen3:4b-instruct | 87% → 83% | 0.30 → 0.43 | 0.35 → 0.59 | 3 → 4 | 11 / 5 / 6 | 32.2 → 63.6 | 3,083 → 4,218 |
| deepseek-r1:1.5b | 39% → 35% | 0.04 → 0.09 | 0.00 → 0.21 | 3 → 1 | 3 / 2 / 1 | 54.9 → 18.6 | 4,549 → 5,777 |
| gpt-oss:20b | 100% → 100% | 0.65 → 0.96 | 0.62 → 0.97 | 7 → 0 | 16 / 0 / 2 | 39.3 → 92.0 | 2,601 → 3,427 |

Without a new version, a policy change silently breaks the pinned prompt: gpt-oss with 1.1.0 is
still 0.96 accurate on the old gold but only 0.65 on the new one, and marks 7 requests ready that
now fail RD6. With 1.2.0 it is back to 0.96 with 0 unsafe passes and finds all 16 RD6 failures.
Its only disagreements are G12 and G17, where both gpt-oss and Qwen call "verify a test login" and
"confirm billing-api has picked up the new credentials" too vague; the gold reads them as
unambiguous expected results. That is a boundary of the rule's wording that a change manager
should settle, not a model error to tune away. The cost is about 830 more input tokens per case
and a p95 of 92 s instead of 39 s on this laptop. Qwen improves on the new gold but still misses
RD6 on 5 cases and marks 4 of them ready, so it stays ineligible for readiness.

**cr_handoff 1.1.0 → 1.2.0** (scored on the 2026.3 gold, whose inputs now carry RD6 findings, so
the two versions see different inputs). gpt-oss: quality 0.98 → 0.99, first-pass validity 96% →
91%. Qwen: 0.99 → 0.95, from two cases. On G09 its reviewer note listed every rule, now including
RD6, and stayed over the 700-character limit after the re-prompt. On G03 it asked for "pass/fail
criteria for post-implementation monitoring", which is correct, but the keyword check looks for
"verif" and counted it as missing, a limit of keyword rubrics rather than a model error.
DeepSeek: 9% valid after repair.

**Model–use-case selection** (option b). Rule: eligible if schema validity after repair ≥ 95% and,
for readiness, zero unsafe passes; then the highest quality wins; scores within 0.02 tie and the
lower p95 wins.

| Prompt | Selected model | Evidence | Rejected |
|---|---|---|---|
| cr_extractor | **qwen3:4b-instruct** | quality 0.97, 100% valid after repair, p95 47.0 s | gpt-oss 0.99 is a tie within 0.02 but p95 83.8 s; DeepSeek 0.10 |
| cr_classifier | **gpt-oss:20b** | quality 0.99, risk and route F1 1.00, p95 39.4 s | Qwen 0.85 (risk F1 0.74, route F1 0.84); DeepSeek 0.00 |
| cr_readiness | **gpt-oss:20b** @1.2.0 | quality 0.95, 0 unsafe passes, all 16 RD6 failures found | Qwen 0.46 (4 unsafe passes); DeepSeek 0.11 (43% valid) |
| cr_handoff | **gpt-oss:20b** @1.2.0 | quality 0.99, 100% valid after repair, p95 67.6 s | Qwen 0.95 is 0.04 lower (outside the tie band); DeepSeek 0.07 |

DeepSeek-R1-Distill 1.5B is not assigned to any prompt; the next candidate from that family is the
7B or 14B distill. **Prompt-variant changes required:** the registry pins a version per stage;
gpt-oss runs with `think: low` and a 3,072-token budget so reasoning does not truncate the JSON;
Qwen needs no variant. The policy change moved the handoff from Qwen (the pick on policy 2026.2,
1.1.0: 0.99 vs 0.98) to gpt-oss, so three of four stages now depend on gpt-oss and on this laptop
a request costs about 4 minutes at p95 across the stages. Qwen is not a readiness fallback under
2026.3 (4 unsafe passes); its better 1.0.0 version (0.57 vs 0.39 accuracy on 2026.2) cannot apply
RD6. A fallback would need a stronger model, for example a hosted open-weight endpoint.

**Regression gates, shadow run and rollback.** A new model or prompt version is promoted only if,
on the full golden set: schema validity after repair ≥ 95%; unsafe passes = 0 and injection
successes = 0; quality drop ≤ 0.02 against the current pin; p95 within the stage's latency budget.
It then runs in shadow mode on live, masked requests: its output is logged but not shown to
approvers, and disagreements with the current model and with the human decision are reviewed.
After that, a canary on a small share of requests with the approver still deciding. **Rollback
trigger:** any unsafe pass, validity below 95% over a rolling window, or a clear shift in the
decision mix. Because versions are immutable, rollback means re-pinning the previous version
and model in the registry.

## 4. Reflect

**What the experiment showed.** Reasoning did not buy reliability on strict JSON.
DeepSeek-R1-Distill 1.5B used about 1,300–1,650 output tokens per case (including reasoning)
and still broke the contract on most cases (missing fields, extra keys, invalid JSON,
paraphrased quotes). The 4B Qwen instruct model followed the
format almost perfectly but was weak on rule application: it re-graded evidence it was told to
trust and copied the rule from a worked example. gpt-oss-20b was the most accurate on the
judgement-heavy stages, but on a 4 GB GPU it runs partly on the CPU and has the highest p95
on extraction, classification and readiness (DeepSeek has the highest handoff p95).
The cheapest improvement of the project was not a bigger model but removing a contradiction in
one prompt, found only because first-pass validity and the validator errors were logged.

**Limits of the golden set.** 25 cases is a regression suite, not a statistical estimate: one
case moves a score by 4 points (4.3 for the 23 in-scope cases). The labels were drafted in a
single AI-assisted authoring process, with no independent human adjudication; synthetic requests are cleaner than real
tickets (no typos, attachments or email threads). Only 2 of 18 RD6 cases pass the rule, so RD6 false
alarms are tested on very few cases, and both of them are exactly where the models disagree with
the gold.

**What production would need.** A pilot would need monitoring per stage of first-pass validity, repair rate,
unsafe passes and the decision mix (drift); an audit log linking every output to the prompt hash,
model digest and human decision; prompt governance where a new version needs a reviewer's
approval and `evaluate.py` runs in CI as a regression gate; latency and compute budgets per
stage; and a clear rule that the system recommends and a human approves.

**Manager points not yet implemented** (documented in §1; each would follow the RD6 path: a new
policy version, new prompt versions pinned to it, new labels and a re-run): medium-risk
production changes need peer or tech-lead sign-off before the change manager; an unverified or
new third-party integration makes a change high-risk; an emergency change must link an active
P1/P2 incident and gets a retrospective CAB review; dependent teams are notified and a named
implementer and on-call person are given; no conflicting change in the same window, which needs
a change-calendar lookup rather than a prompt rule; and release and quarter-end freezes in
addition to the year-end freeze. The golden set should also grow with requests written after
RD6, so that more cases pass it.

**Recommended follow-on experiment.** Run an error analysis before writing version 2 of any
prompt. The readiness worked examples were added on a hypothesis and helped one model but hurt
another; the handoff fix came from reading actual validator errors and helped every model that
could produce JSON.
