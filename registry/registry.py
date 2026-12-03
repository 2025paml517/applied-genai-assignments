"""File-based prompt registry.

One YAML file per immutable prompt version: ``registry/prompts/<id>@<semver>.yaml``.

    from registry import PromptRegistry
    registry = PromptRegistry()
    prompt = registry.get("cr_readiness", version="1.1.0", model="qwen3:4b-instruct")
    rendered = prompt.render({"request_text": ..., "facts": ..., "classification": ...})
    rendered.messages, rendered.params, rendered.output_model

Run ``python -m registry`` to list every prompt and version.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Literal

import yaml
from jinja2 import Environment, StrictUndefined
from pydantic import BaseModel, ConfigDict, Field, model_validator

from schemas import SCHEMAS, compact_json_schema

ROOT = Path(__file__).resolve().parent
SEMVER = r"^\d+\.\d+\.\d+$"
# Prompts without an explicit policy_version were written against this policy (shared/policy.yaml).
DEFAULT_POLICY_VERSION = "2026.2"


def _semver_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def to_json(value: Any, indent: int | None = None) -> str:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    return json.dumps(value, ensure_ascii=False, indent=indent)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ChangelogEntry(_Strict):
    version: str = Field(pattern=SEMVER)
    date: date
    change: str = Field(min_length=5)


class Example(_Strict):
    note: str = ""
    input: dict[str, Any]
    output: dict[str, Any]


class ModelVariant(_Strict):
    params: dict[str, Any] = Field(default_factory=dict)
    system_suffix: str = ""
    system_as_user: bool = False  # e.g. DeepSeek-R1 recommends no system message


class Template(_Strict):
    system: str = Field(min_length=50)
    user: str = Field(min_length=10)


class PromptSpec(_Strict):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]+$")
    version: str = Field(pattern=SEMVER)
    owner: str
    description: str = Field(min_length=10)
    task_type: Literal["extraction", "classification", "validation", "generation"]
    created_at: date
    policy_version: str = DEFAULT_POLICY_VERSION
    input_schema: str
    output_schema: str
    default_params: dict[str, Any]
    model_variants: dict[str, ModelVariant] = Field(default_factory=dict)
    template: Template
    examples: list[Example] = Field(default_factory=list)
    changelog: list[ChangelogEntry] = Field(min_length=1)

    @model_validator(mode="after")
    def _consistent(self) -> "PromptSpec":
        for name in (self.input_schema, self.output_schema):
            if name not in SCHEMAS:
                raise ValueError(f"unknown schema '{name}'")
        if self.version not in {entry.version for entry in self.changelog}:
            raise ValueError(f"changelog has no entry for version {self.version}")
        return self

    @property
    def input_model(self) -> type[BaseModel]:
        return SCHEMAS[self.input_schema]

    @property
    def output_model(self) -> type[BaseModel]:
        return SCHEMAS[self.output_schema]


@dataclass
class RenderedPrompt:
    prompt_id: str
    version: str
    model: str | None
    messages: list[dict[str, str]]
    params: dict[str, Any]
    output_model: type[BaseModel]
    context: dict[str, Any]
    prompt_sha: str


@dataclass
class ResolvedPrompt:
    spec: PromptSpec
    model: str | None
    params: dict[str, Any]
    system_suffix: str
    system_as_user: bool
    sha: str
    registry: "PromptRegistry" = field(repr=False)

    @property
    def output_model(self) -> type[BaseModel]:
        return self.spec.output_model

    @property
    def policy(self) -> dict[str, Any]:
        return self.registry.policies[self.spec.policy_version]

    def system_text(self) -> str:
        examples = [
            {"note": ex.note, "input": to_json(ex.input), "output": to_json(ex.output)}
            for ex in self.spec.examples
        ]
        text = self.registry.jinja.from_string(self.spec.template.system).render(
            policy=self.policy,
            output_schema=to_json(compact_json_schema(self.spec.output_model)),
            examples=examples,
        )
        if self.system_suffix:
            text = f"{text.rstrip()}\n\n{self.system_suffix.strip()}"
        return text.strip()

    def render(self, inputs: BaseModel | dict[str, Any]) -> RenderedPrompt:
        validated = self.spec.input_model.model_validate(
            inputs.model_dump(mode="json") if isinstance(inputs, BaseModel) else inputs
        )
        data = validated.model_dump(mode="json")
        user = self.registry.jinja.from_string(self.spec.template.user).render(**data).strip()
        system = self.system_text()
        if self.system_as_user:
            messages = [{"role": "user", "content": f"{system}\n\n{user}"}]
        else:
            messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        return RenderedPrompt(
            prompt_id=self.spec.id,
            version=self.spec.version,
            model=self.model,
            messages=messages,
            params=dict(self.params),
            output_model=self.spec.output_model,
            context=self.registry.validation_context(data),
            prompt_sha=self.sha,
        )


class PromptRegistry:
    def __init__(self, root: Path | str = ROOT):
        self.root = Path(root)
        self.policies = self._load_policies()
        self.policy = self.policies[DEFAULT_POLICY_VERSION]
        self.jinja = Environment(undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True, autoescape=False)
        self.jinja.filters["to_json"] = to_json
        self._specs: dict[str, dict[str, PromptSpec]] = {}
        self._shas: dict[tuple[str, str], str] = {}
        for path in sorted((self.root / "prompts").glob("*.yaml")):
            self._load(path)

    def _load_policies(self) -> dict[str, dict[str, Any]]:
        """Policy files are immutable: shared/policy.yaml is 2026.2, later ones are shared/policy@<version>.yaml.
        A prompt YAML pins its policy_version, so the prompt sha also identifies the policy it renders."""
        policies: dict[str, dict[str, Any]] = {}
        for path in [self.root / "shared" / "policy.yaml", *sorted((self.root / "shared").glob("policy@*.yaml"))]:
            policy = yaml.safe_load(path.read_text(encoding="utf-8"))
            expected = path.stem.split("@", 1)[1] if "@" in path.stem else DEFAULT_POLICY_VERSION
            if str(policy["version"]) != expected:
                raise ValueError(f"{path.name}: version {policy['version']} does not match '{expected}'")
            policies[expected] = policy
        return policies

    def _load(self, path: Path) -> None:
        raw = path.read_bytes()
        spec = PromptSpec.model_validate(yaml.safe_load(raw))
        if path.stem != f"{spec.id}@{spec.version}":
            raise ValueError(f"{path.name}: file name must be '{spec.id}@{spec.version}.yaml'")
        if spec.version in self._specs.get(spec.id, {}):
            raise ValueError(f"duplicate prompt version {spec.id}@{spec.version}")
        if spec.policy_version not in self.policies:
            raise ValueError(f"{path.name}: unknown policy_version {spec.policy_version}; have {sorted(self.policies)}")
        for i, example in enumerate(spec.examples):
            example_input = spec.input_model.model_validate(example.input).model_dump(mode="json")
            try:
                spec.output_model.model_validate(example.output, context=self.validation_context(example_input))
            except Exception as exc:
                raise ValueError(f"{path.name}: example {i} output is invalid: {exc}") from exc
        self._specs.setdefault(spec.id, {})[spec.version] = spec
        self._shas[(spec.id, spec.version)] = hashlib.sha256(raw).hexdigest()[:12]

    @property
    def service_ids(self) -> list[str]:
        return [service["id"] for service in self.policy["services"]]

    def validation_context(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """Facts an output must stay consistent with; read by context-aware validators."""
        facts = inputs.get("facts") or {}
        return {
            "request_text": inputs.get("request_text"),
            "request_id": inputs.get("request_id") or facts.get("request_id"),
            "service_ids": self.service_ids,
            "decision": (inputs.get("readiness") or {}).get("decision"),
            "approval_route": (inputs.get("classification") or {}).get("approval_route"),
        }

    def list(self) -> list[str]:
        return sorted(self._specs)

    def versions(self, prompt_id: str) -> list[str]:
        if prompt_id not in self._specs:
            raise KeyError(f"unknown prompt '{prompt_id}'; available: {self.list()}")
        return sorted(self._specs[prompt_id], key=_semver_key)

    def spec(self, prompt_id: str, version: str = "latest") -> PromptSpec:
        versions = self.versions(prompt_id)
        resolved = versions[-1] if version == "latest" else version
        if resolved not in versions:
            raise KeyError(f"{prompt_id} has no version {version}; available: {versions}")
        return self._specs[prompt_id][resolved]

    def get(self, prompt_id: str, version: str = "latest", model: str | None = None) -> ResolvedPrompt:
        spec = self.spec(prompt_id, version)
        variant = spec.model_variants.get(model or "", ModelVariant())
        return ResolvedPrompt(
            spec=spec,
            model=model,
            params={**spec.default_params, **variant.params},
            system_suffix=variant.system_suffix,
            system_as_user=variant.system_as_user,
            sha=self._shas[(spec.id, spec.version)],
            registry=self,
        )

    def render(self, prompt_id: str, inputs: BaseModel | dict[str, Any], version: str = "latest",
               model: str | None = None) -> RenderedPrompt:
        return self.get(prompt_id, version, model).render(inputs)

    def sha(self, prompt_id: str, version: str = "latest") -> str:
        spec = self.spec(prompt_id, version)
        return self._shas[(spec.id, spec.version)]

    def policy_for(self, prompt_id: str, version: str = "latest") -> dict[str, Any]:
        return self.policies[self.spec(prompt_id, version).policy_version]
