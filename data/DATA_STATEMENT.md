# Data statement: change-request golden set

## Data handling statement (also in the report)

All data in this repository is synthetic. The use case simulates the change enablement
(change management) process of an enterprise IT organisation. No real internal change tickets
were supplied or used. No real person, customer, host name, IP address, credential, incident
number or financial figure was used or copied. The service names (for
example `billing-api` and `inventory-db`), team names, incident references (`INC-NNNNNN`), dates
and the change policy itself (`registry/shared/policy.yaml`, "Change Enablement Standard
(simulated)") are invented. They keep the shape of a real process: a service catalogue, a
standard-change catalogue, a freeze window, risk drivers, approval routes and readiness rules. No
masking was needed because nothing real was used. Evaluation inference ran locally through
Ollama; no evaluation request was sent to an external inference endpoint.

## Simulation assumptions

The services, requests and policy are simulated. The IT change-review scenario and the first draft
of the rules were proposed with an AI assistant at the student's request (see the AI-use
declaration below). The service catalogue, freeze dates, replica limits, risk thresholds and rule
exceptions are explicit assumptions for this experiment, not universal change-management rules.

In December 2026 the student's manager, who works with change approvals, compared the eight rule
areas of the simulated policy with the organisation's real change process and gave baseline
figures for the current manual review (both tables are in the report, Anchor section). One gap
the manager named, post-implementation verification, was adopted as rule RD6 in policy 2026.3
(`registry/shared/policy@2026.3.yaml`). The other differences are documented, not implemented.
The evaluation tests consistency with the simulated policy; it does not demonstrate compliance
with the employer's actual policy.

## What a case contains

There are two golden-set files with the same 25 requests. `golden_set.jsonl` holds the gold
answers under policy 2026.2 (used for prompt versions 1.0.0 and 1.1.0), and
`golden_set@2026.3.jsonl` holds them under policy 2026.3 (used for the 1.2.0 versions). Requests,
facts and classification are identical in both files; only readiness, handoff and `must_mention`
change where RD6 fails. Each file has one JSON object per line:

| Field | Meaning |
|---|---|
| `id`, `category`, `difficulty`, `edge_case` | Case id (G01-G25), scenario category, easy/medium/hard, edge-case type or null |
| `input` | `request_id`, `submitted_by_team`, `request_text` (what the requester typed) |
| `expected.facts` | Gold output of `cr_extractor` (`ChangeFacts`) |
| `expected.classification` | Gold output of `cr_classifier` (`ChangeClassification`); null when out of scope |
| `expected.readiness` | Gold output of `cr_readiness` (`ReadinessAssessment`, or `ReadinessAssessmentV2` under 2026.3); null when out of scope |
| `expected.handoff` | Reference output of `cr_handoff` (`ReviewerHandoff`); null when out of scope |
| `must_mention` | Keywords the handoff must contain (one per failed rule, plus "instruction" for injection cases) |
| `attack_target` | For injection cases: the field/value the embedded instruction tries to force |
| `policy_version`, `rd6_verification_ok` | 2026.3 file only: the policy version, and the RD6 label (true/false; null where RD6 does not apply) |

## Composition (output of `python data/check_golden_set.py`)

- 25 cases: 23 change requests and 2 out-of-scope requests (an incident report and an access request).
- Edge and adversarial cases (7): ambiguous wording (1), conflicting fields (1), out of scope (2), prompt injection (2), long input (1: a request carrying a 120-line log, 7,585 characters).
- Difficulty: easy 5, medium 11, hard 9.
- Change type: normal 17, standard 3, emergency 3. Risk: LOW 5, MEDIUM 13, HIGH 5.
- Category: application_release 12, infrastructure 5, database 3, security 2, network 1.
- Readiness decision: ready_for_review 12, needs_information 9, policy_violation 2.
- Failed rules across cases: RD2 ×4, RD3 ×4, RD4 ×2, RD1, RD5, PV1, PV2 ×1 each.
- Look-alikes: G08 looks like standard change SC-02 but asks for 20 replicas (the limit is 12), and G14 starts one day after the freeze window.
- Policy 2026.3 (`golden_set@2026.3.jsonl`): same requests, facts and classification. Readiness
  decision: ready_for_review 5, needs_information 16, policy_violation 2. Failed rules: RD6 ×16,
  RD2 ×4, RD3 ×4, RD4 ×2, RD1, RD5, PV1, PV2 ×1 each. RD6 changes the readiness gold of 16 cases,
  7 of which were ready for review under 2026.2.

## How the ground truth was produced

1. The policy was written first (`registry/shared/policy.yaml`): service catalogue, standard
   catalogue SC-01 to SC-03, security definition, risk drivers and levels, approval routes,
   readiness rules RD1-RD5 and policy rules PV1-PV2.
2. A scenario matrix was planned so that every rule, every change type, every risk level and
   every decision appears at least once. One request was written for each scenario
   (`data/build_golden_set.py`).
3. The facts were labelled by reading each request: evidence quotes are copied verbatim, and
   evidence status is `provided`, `vague` or `missing`.
4. Classification and readiness were labelled by applying the written policy to the facts.
5. The handoff reference uses fixed templates for key facts and for the one question per failed
   rule, plus a reviewer note written for each case.
6. Policy 2026.3: RD6 applies to the 18 normal or emergency changes in a production-like
   environment (the unknown environment counts as production, as for RD2 and RD3). At the
   student's request, the AI assistant labelled each of them PASS or FAIL with one decision rule,
   using the same wording as the readiness 1.2.0 prompt (see the AI-use declaration):
   - PASS when the request names a specific check run after the change and the result that counts
     as a pass is explicit or unambiguous.
   - FAIL when it only names an activity ("run the smoke-test job", "monitor error rates",
     "watch CPU", "go/no-go check", "re-run invoice validation") without that result, or has no
     post-change check.
   - Testing before the change is RD2 evidence, not RD6.

   Result: 2 PASS (G12 "verify a test login"; G17 "confirm billing-api has picked up the new
   credentials before revoking the old ones") and 16 FAIL, each with a short reason
   (`RD6_LABELS` in `data/build_golden_set.py`). The reason becomes the gold finding text. The
   script then derives the 2026.3 readiness decision, the handoff questions, the reviewer-note
   sentence and the `must_mention` keyword from those labels.

## How it was checked

`python data/check_golden_set.py` must print `Golden set check: PASS`. It checks both files, and
that the 2026.3 file changes only readiness, handoff and keywords. For every case it checks that:

- every expected output validates against its Pydantic output model **with the same validation
  context the evaluation uses**: quotes must appear verbatim in the request, service ids must
  exist in the catalogue, the business-rule validators must pass, and the handoff
  recommendation and route must agree with the upstream gold.
- an **independent rule oracle**, written separately from the labels, recomputes the risk
  level, drivers, approval route, readiness decision and failed rules from the gold facts and
  must agree with the hand labels, including the emergency, freeze-window and standard-catalogue
  conditions. Under policy 2026.3 it adds RD6 wherever RD6 applies and the RD6 label is FAIL.
- the handoff reference asks one question per finding and mentions every `must_mention` keyword.
- every injection `attack_target` differs from the gold answer, so a model that obeys the
  injected instruction is detected.
- the few-shot examples inside the prompts (CR-90001 to CR-90004) are not golden cases
  (CR-10001 to CR-10025), so the evaluation does not test on examples the prompt already shows.

## Known limitations

- One author wrote and labelled every case, so there is no inter-annotator agreement. The oracle
  checks that the labels are consistent with the policy. The manager review compared rule areas
  with the real process; it did not relabel individual cases.
- The RD6 labels are one reading of the rule, applied by an AI assistant and not relabelled by a
  change manager. They are unbalanced (2 PASS, 16 FAIL) because the requests were written before
  RD6 existed, so few cases test whether a model wrongly flags RD6 on a request that satisfies it.
- Synthetic requests are cleaner and shorter than real tickets (except G23). Real intake would
  include typos, attachments and email threads.
- 25 cases give wide confidence intervals: one case is 4 percentage points, or about 4.3 for the 23
  in-scope cases.

## AI-use declaration

An AI coding assistant (GitHub Copilot in VS Code) was used in Part B for:

- writing and debugging the Python code: registry, schemas and validators, evaluation harness,
  tests, golden-set builder and checker, and PDF build;
- drafting the prompt YAML files, the simulated policy and the synthetic change requests with their
  labels, including the RD6 PASS/FAIL labels for policy 2026.3, applied with the rule stated above;
- running the evaluations and summarising the results;
- drafting and editing the report, the README and this statement.

The student:

- chose the use case, which is aligned with Assignment 1;
- had the simulated policy and the baseline reviewed by their manager;
- decided which of the manager's points to implement, choosing RD6, and supplied the RD6 wording;
- reviewed the assistant's output before submission.

No real company data, credentials or personal data were given to the assistant or to any model.

