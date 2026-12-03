# Part B: Versioned Prompt Registry with Schema-Validated Evaluation

PCAM ZG516 Applied Generative AI, Assignment 2, Part B (individual). Owner: Chinnannan, Sharavanan.

**Deliverables:** this repository, and the report [report.pdf](report.pdf) (8 pages or fewer).
The report source is [report/REPORT.md](report/REPORT.md); rebuild the PDF with
`python report/build_pdf.py`. Measured model results in the report come from the saved outputs under
[eval/results/](eval/results/), summarised in [eval/results/comparison.md](eval/results/comparison.md).
Data provenance and handling: [data/DATA_STATEMENT.md](data/DATA_STATEMENT.md).

## Use case in one paragraph

Before a change to an IT system can go live, a human change approver reviews a free-text change
request. Many requests arrive incomplete: no rollback plan, test evidence such as "tested
locally", no start time, or a start date inside the year-end freeze. Approvers spend time finding
these gaps and sending the requests back. This project prepares a request for review with four
prompts. The approval decision stays with the human. The organisation, services and policy are
simulated; see [data/DATA_STATEMENT.md](data/DATA_STATEMENT.md).

The services, requests and [policy](registry/shared/policy.yaml) are simulated; no employer data
is used. The student's manager, who works with change approvals, compared the simulated rules with
the real process and supplied baseline figures. One rule from that review, RD6
(post-implementation verification), was added as policy 2026.3 with new prompt versions; the
other differences are listed in the report. The report states the exact evaluated rules and their
exceptions.

```text
 request text ─► P1 cr_extractor ─► ChangeFacts ─► P2 cr_classifier ─► ChangeClassification
                  (extraction)       (validated)    (classification)     (validated)
                                                                                │
   human approver ◄─ ReviewerHandoff ◄─ P4 cr_handoff ◄─ ReadinessAssessment ◄─ P3 cr_readiness
                      (validated)        (generation)      (validated)            (validation)
```

| Prompt | Role | Versions | Output |
|---|---|---|---|
| `cr_extractor` | Pull structured facts out of the request, with verbatim evidence quotes; detect out-of-scope requests | 1.0.0 | `ChangeFacts` |
| `cr_classifier` | Change type (standard/normal/emergency), category, risk level and drivers, approval route | 1.0.0 | `ChangeClassification` |
| `cr_readiness` | Check rules RD1-RD5 (RD6 from 1.2.0) and PV1-PV2; decide ready / needs information / policy violation | 1.0.0, 1.1.0, 1.2.0 | `ReadinessAssessment` (`ReadinessAssessmentV2` from 1.2.0) |
| `cr_handoff` | Write the reviewer handoff: headline, key facts, questions for the requester, note | 1.0.0, 1.1.0, 1.2.0 | `ReviewerHandoff` |

Versions 1.0.0 and 1.1.0 pin policy 2026.2 ([policy.yaml](registry/shared/policy.yaml)); the
1.2.0 versions pin policy 2026.3 ([policy@2026.3.yaml](registry/shared/policy@2026.3.yaml)),
which adds RD6.

## Plain-language walkthrough

Think of the system as four assistants preparing a folder for a human reviewer:

1. **Extractor:** reads the request and fills in facts, without inventing evidence.
2. **Classifier:** decides which kind of change it is, its risk and who should review it.
3. **Readiness checker:** compares those facts with the simulated rules and lists missing items
   or policy violations.
4. **Handoff writer:** turns the checked results into a concise note and questions for the requester.

For example, golden case G03 describes a customer-portal deployment with only local developer
testing and no rollback plan. Its correct readiness label is `needs_information`, with RD2
(insufficient testing) and RD3 (missing rollback). The reviewer should request those details,
not approve the change. The December 3 start date is outside the simulated freeze, so PV1 must
not be flagged. Under policy 2026.3 (prompt versions 1.2.0), G03 also fails RD6: error rates
are monitored for 15 minutes, but no threshold says what counts as a pass. This is a walkthrough
of the gold label, not a claim that every model gets it right.

Pydantic is the form checker: it rejects malformed or contradictory outputs. It cannot prove
every fact or decision is correct. The golden set is the answer key used to measure that
correctness. The registry stores the version of each instruction sheet, making comparisons and
rollbacks reproducible.

The measured results support Qwen for extraction, and gpt-oss for classification, readiness
and handoff (under policy 2026.2 Qwen was also the handoff pick). DeepSeek 1.5B failed too many output checks for selection. The principal lesson
is that valid JSON is not the same as a correct decision, and a longer prompt can help one model
while making another worse. These are experimental conclusions, not evidence of production readiness.

## Setup

0. Get the code: `git clone https://github.com/2025paml517/applied-genai-assignments` and
   `cd applied-genai-assignments` (or unzip the submitted ZIP and `cd Part-B`).
1. Install Python 3.11 or newer (tested with 3.13) and the dependencies:
   ```powershell
   pip install -r requirements.txt
   ```
2. Install [Ollama](https://ollama.com) (tested with 0.40.16) and pull the three open-weight models:
   ```powershell
   ollama pull qwen3:4b-instruct      # Qwen family    (Qwen3-4B-Instruct-2507, Q4_K_M, 2.5 GB)
   ollama pull deepseek-r1:1.5b       # DeepSeek family (R1-Distill-Qwen-1.5B, Q4_K_M, 1.1 GB)
   ollama pull gpt-oss:20b            # OpenAI gpt-oss-20b (MXFP4, 13 GB)
   ```
   No API key is needed. Once the models are pulled and the Qwen tokenizer used by
   `token_count.py` has been downloaded once from Hugging Face, everything runs offline (set
   `HF_HUB_OFFLINE=1`). `models/config.yaml` records the provider, quantisation and hardware.

## Reproduce the evaluation: one command

```powershell
python eval/evaluate.py --model all --prompt-version all
```

This runs every prompt version on the 25 golden cases for all three models. It writes per-case
logs, a summary CSV per model and the cross-model comparison
[eval/results/comparison.md](eval/results/comparison.md). On the reference laptop (RTX A2000
4 GB, 32 GB RAM) the full run of all 8 prompt versions took about 4.1 hours: qwen3:4b-instruct
about 67 min, deepseek-r1:1.5b about 52 min and gpt-oss:20b about 126 min, because gpt-oss runs
partly on the CPU.

Other useful commands:

```powershell
python eval/evaluate.py --model qwen3:4b-instruct --prompt-version latest      # one model, latest versions
python eval/evaluate.py --model gpt-oss:20b --prompt-version cr_readiness@1.0.0  # one pinned prompt version
python eval/evaluate.py --model deepseek-r1:1.5b --cases G03,G21                 # quick check -> eval/results/_smoke
python eval/evaluate.py --summarize-only                                         # rebuild comparison.md from saved results
python eval/evaluate.py --rescore --model all --prompt-version cr_readiness@1.2.0  # re-score saved outputs after a gold fix
python data/build_golden_set.py    # regenerate both golden-set files from the script
python token_count.py              # per-prompt token counts and the >= 4,000 check
python data/check_golden_set.py    # verify both golden-set files (must print PASS)
python -m registry                 # list prompts and versions
python -m pytest -q tests          # offline tests (no model needed)
python run_pipeline.py --case G03  # one request through all four prompts, chained
python report/build_pdf.py         # rebuild report.pdf from report/REPORT.md (needs mistune + Edge or Chrome)
```

## Repository layout

```text
applied-genai-assignments/   (Part-B/ in the submitted ZIP)
├── README.md
├── requirements.txt
├── registry/
│   ├── prompts/*.yaml          # 8 immutable prompt versions: <id>@<semver>.yaml
│   ├── shared/policy.yaml      # the (simulated) change policy, version 2026.2
│   ├── shared/policy@2026.3.yaml  # policy 2026.3: adds RD6 (post-implementation verification)
│   └── registry.py             # load / list / versions / get / render API, policy pinning
├── schemas/change_request.py   # Pydantic v2 input and output models + business-rule validators
├── data/
│   ├── build_golden_set.py     # source of the 25 synthetic example cases
│   ├── golden_set.jsonl        # generated from the script above: gold under policy 2026.2
│   ├── golden_set@2026.3.jsonl # the same 25 requests, gold under policy 2026.3 (RD6)
│   ├── check_golden_set.py     # schema + independent rule-oracle check of every case, both policies
│   └── DATA_STATEMENT.md       # provenance, data handling statement, AI-use declaration
├── eval/
│   ├── evaluate.py             # one-command evaluation and comparison
│   ├── metrics.py              # task metrics per prompt, aggregation
│   ├── llm.py                  # Ollama client + OpenAI-compatible client for hosted endpoints
│   └── results/                # per model: <prompt>@<version>/cases.jsonl + summary.json, cases.csv, summary.csv
├── models/config.yaml          # models, provider, quantisation, licence, cost, hardware
├── token_count.py              # proves >= 4,000 tokens, none under 500
├── run_pipeline.py             # chained demo of the full workflow
├── tests/test_core.py          # registry, validators, repair path, harness, pipeline
├── report/
│   ├── REPORT.md               # report source (Anchor, Apply, Analyse, Reflect)
│   └── build_pdf.py            # REPORT.md -> report.pdf (mistune + headless Edge/Chrome)
└── report.pdf                  # the submitted report, 8 pages or fewer
```

## How the registry works

- **One YAML file per immutable version**, named `<id>@<semver>.yaml`. To change a prompt you
  add a new file with a higher version and a changelog entry; old versions stay, so any result
  can be reproduced. Each file has the metadata the brief requires: id, version, owner,
  description, task_type, created_at, input_schema, output_schema, default_params,
  model_variants, template (system and user), examples and changelog.
- **Policy versioning.** Each prompt version pins a `policy_version`. Policy files are immutable
  like prompts: `shared/policy.yaml` is 2026.2 and later policies are `shared/policy@<version>.yaml`.
  A policy change is therefore a new prompt version, never an edit, and the prompt sha identifies
  the policy too. Each version is scored on the golden set of the policy it pins
  (`data/golden_set.jsonl` for 2026.2, `data/golden_set@<version>.jsonl` otherwise). The
  comparison also re-scores the saved outputs of older readiness versions on the newest policy's
  gold ("policy drift"), showing what an unchanged prompt would let through.
- **Composition.** The system template has the role, the business rules (rendered from the
  pinned policy file), the few-shot examples and the output contract (the JSON schema
  generated from the Pydantic output model). The user template holds the request data inside
  `<request_text>` tags. Jinja2 runs with `StrictUndefined`, so a missing variable is an error
  instead of an empty string.
- **Model variants.** `registry.get(id, version, model)` merges `default_params` with the
  model's variant. DeepSeek-R1 gets `think: true`, a larger token budget and the system text moved
  into the user message (DeepSeek's recommendation). gpt-oss gets `think: low`. Qwen
  instruct needs no change.
- **Checks at load time.** Metadata is validated, the file name must match id@version, and
  every few-shot example output must pass the prompt's own output schema.

```python
from registry import PromptRegistry
registry = PromptRegistry()
prompt = registry.get("cr_readiness", version="1.2.0", model="gpt-oss:20b")
prompt.spec.policy_version  # "2026.3"
rendered = prompt.render({"request_text": ..., "facts": ..., "classification": ...})
rendered.messages, rendered.params, rendered.output_model
```

## How validation and evaluation work

- **Validation.** Every model reply is parsed with
  `OutputModel.model_validate_json(reply, context=...)`. The context lets validators check the
  reply against the input: evidence quotes must appear verbatim in the request, services must
  exist in the catalogue, the request_id must match, and the handoff must repeat the upstream
  decision and route. Business-rule validators encode the policy: a standard change must be LOW
  risk and pre-approved, an emergency change goes to the emergency CAB, the risk level must match
  the risk drivers, the decision must match the findings, and the handoff must never claim the
  change is approved.
- **Repair is reported separately.** Step 1 checks whether the reply is valid as returned
  (*first pass*). Step 2 strips `<think>` tags and code fences and keeps the outermost `{...}`
  (*cleanup*). Step 3 sends the validator errors back once (*re-prompt*). Each case logs which
  step succeeded.
- **Each prompt is scored in isolation.** Each prompt receives the gold outputs of the prompts
  before it, so its score reflects only that prompt on that model. Out-of-scope cases stop after
  the extractor. `run_pipeline.py` shows the chained production flow instead.
- **Metrics.** An invalid output scores 0 on task metrics.

  | Prompt | Task metrics | Quality score used for selection |
  |---|---|---|
  | extractor | per-field accuracy (13 fields), exact match, services set-F1 | mean field accuracy |
  | classifier | accuracy and macro-F1 for change type, category, risk level and route; risk-driver set-F1 | mean of 4 labels + drivers exact |
  | readiness | decision accuracy and macro-F1, rule-id precision/recall/F1, **unsafe passes** (not ready but passed), false alarms, business-rule rejections | mean of decision accuracy and rule F1 per case |
  | handoff | deterministic rubric: keyword coverage, correct number of questions, no invented numbers; ROUGE-L of the note as a secondary metric | rubric mean |

  For every prompt and model the harness also reports first-pass and after-repair schema
  validity, latency p50/p95, average input and output tokens, estimated cost (0 for local),
  reasoning-tag leakage, refusals and prompt-injection success. Failure categories are
  schema_break, wrong_class, hallucinated_field, missed_field, wrong_value, missed_rule,
  false_alarm_rule, unsafe_pass, hallucinated_number, reasoning_tag_leakage, refusal and
  injection_success.
- **Model selection.** `comparison.md` suggests a model per prompt. A model is eligible if its
  schema validity after repair is at least 95% (and, for readiness, it has no unsafe passes).
  Among eligible models the highest quality wins; scores within 0.02 count as a tie, and then
  the lower p95 latency wins.

## Results at a glance (full run, 25 golden cases)

Latest prompt versions. Full tables: [eval/results/comparison.md](eval/results/comparison.md).

| Prompt | qwen3:4b-instruct | deepseek-r1:1.5b | gpt-oss:20b | Suggested |
|---|---|---|---|---|
| cr_extractor@1.0.0 | 0.97 (valid 92% / 100%) | 0.10 (8% / 12%) | 0.99 (96% / 100%) | qwen3:4b-instruct (tie, faster) |
| cr_classifier@1.0.0 | 0.85 (96% / 100%) | 0.00 (0% / 0%) | 0.99 (96% / 100%) | gpt-oss:20b |
| cr_readiness@1.2.0 | 0.46 (83% / 100%) | 0.11 (35% / 43%) | 0.95 (100% / 100%) | gpt-oss:20b |
| cr_handoff@1.2.0 | 0.95 (96% / 96%) | 0.07 (4% / 9%) | 0.99 (91% / 100%) | gpt-oss:20b |

Cells show quality (0-1), then schema validity on the first pass / after repair. Readiness and
handoff 1.2.0 are scored on the policy 2026.3 golden set; the other rows on 2026.2.

- **cr_readiness 1.0.0 → 1.1.0** (procedure table and worked examples): gpt-oss decision accuracy
  rose from 0.83 to 0.96 and false alarms fell from 2 to 0. Qwen fell from 0.57 to 0.39 because it
  still re-grades evidence the facts mark as "provided", and adds 8 freeze-window (PV1) false
  alarms, apparently anchored on the freeze-violation example.
- **cr_handoff 1.0.0 → 1.1.0** (fixes a contradictory key_facts instruction found in error
  analysis): first-pass validity rose from 17% to 96% on gpt-oss and from 91% to 100% on Qwen,
  with quality unchanged or better.
- deepseek-r1:1.5b fails the JSON contract on most cases: missing required fields, extra keys,
  invalid JSON and paraphrased quotes. A 7B or 14B distill is the next model to try.
- **Policy 2026.2 → 2026.3** (adds RD6, post-implementation verification for production
  changes): gpt-oss readiness 1.2.0 found all 16 RD6 failures with 0 unsafe passes; it raised RD6
  on the 2 cases the gold marks as passing (G12, G17). Re-scoring the 1.1.0 outputs on the new gold
  shows the policy drift: gpt-oss accuracy falls from 0.96 to 0.65 with 7 unsafe passes, which is
  why each prompt version pins one policy version.
- Under 2026.3 Qwen has 4 unsafe passes on readiness, so it is not eligible for that stage.
  gpt-oss had no unsafe passes, and no model followed an injected instruction.

## Reproducibility notes

- Temperature 0, seed 42 and `num_ctx` 8192 for every call. The prompt-file sha, model digest,
  Ollama version, hardware and parameters are saved in each `summary.json`.
- Local GPU/CPU inference is not bit-for-bit deterministic across machines, so a re-run can
  differ slightly. Latency depends on the hardware listed in `models/config.yaml`.
- To evaluate a hosted open-weight endpoint instead (for example Groq or Together), add an
  `openai_compatible` entry to `models/config.yaml` (an example is included) and set its API key
  in an environment variable.
