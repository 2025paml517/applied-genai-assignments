"""Pydantic v2 input/output contracts for the change-request readiness workflow.

Every prompt in the registry names one input model and one output model from this
module. Model outputs are parsed with ``model_validate_json(text, context=...)``;
the context carries facts the model must stay consistent with (the request text,
the request id, the service catalogue and upstream decisions).
"""
from __future__ import annotations

import re
from datetime import datetime
from enum import Enum
from typing import Annotated, Any, Literal, Optional

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

REQUEST_ID_PATTERN = r"^CR-\d{5}$"
SERVICE_ID_PATTERN = r"^[a-z][a-z0-9-]{2,40}$"
DATETIME_PATTERN = r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$"
INCIDENT_PATTERN = r"^INC-\d{6}$"


def _ctx(info: ValidationInfo | None, key: str) -> Any:
    return (info.context or {}).get(key) if info is not None else None


def normalise(text: str) -> str:
    """Lower-case and collapse punctuation/whitespace so quote checks ignore formatting."""
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RequestScoped(Contract):
    request_id: str = Field(pattern=REQUEST_ID_PATTERN)

    @field_validator("request_id")
    @classmethod
    def request_id_matches_input(cls, value: str, info: ValidationInfo) -> str:
        expected = _ctx(info, "request_id")
        if expected and value != expected:
            raise ValueError(f"request_id must be '{expected}' (copied from the input)")
        return value


# ---------------------------------------------------------------- enumerations
class Environment(str, Enum):
    production = "production"
    staging = "staging"
    test = "test"
    development = "development"
    unknown = "unknown"


class Urgency(str, Enum):
    routine = "routine"
    expedited = "expedited"
    emergency = "emergency"


class EvidenceStatus(str, Enum):
    provided = "provided"
    vague = "vague"
    missing = "missing"


class ChangeType(str, Enum):
    standard = "standard"
    normal = "normal"
    emergency = "emergency"


class Category(str, Enum):
    application_release = "application_release"
    infrastructure = "infrastructure"
    database = "database"
    network = "network"
    security = "security"


class RiskLevel(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class RiskDriver(str, Enum):
    production = "production"
    data_migration = "data_migration"
    security_component = "security_component"
    downtime_over_30_min = "downtime_over_30_min"
    three_or_more_services = "three_or_more_services"


class ApprovalRoute(str, Enum):
    pre_approved = "pre_approved"
    change_manager = "change_manager"
    cab = "cab"
    emergency_cab = "emergency_cab"


class Decision(str, Enum):
    ready_for_review = "ready_for_review"
    needs_information = "needs_information"
    policy_violation = "policy_violation"


class RuleId(str, Enum):
    # Rule ids of policy 2026.2 (cr_readiness 1.0.0-1.1.0). No docstring: it would enter the rendered schema.
    RD1 = "RD1"
    RD2 = "RD2"
    RD3 = "RD3"
    RD4 = "RD4"
    RD5 = "RD5"
    PV1 = "PV1"
    PV2 = "PV2"


class RuleIdV2(str, Enum):
    # Rule ids of policy 2026.3, which adds RD6 (post-implementation verification).
    RD1 = "RD1"
    RD2 = "RD2"
    RD3 = "RD3"
    RD4 = "RD4"
    RD5 = "RD5"
    RD6 = "RD6"
    PV1 = "PV1"
    PV2 = "PV2"


StandardItem = Literal["SC-01", "SC-02", "SC-03"]
ServiceId = Annotated[str, Field(pattern=SERVICE_ID_PATTERN)]


# ------------------------------------------------------------ stage 1: extract
class ExtractorInput(Contract):
    request_id: str = Field(pattern=REQUEST_ID_PATTERN)
    submitted_by_team: str = Field(min_length=2, max_length=60)
    request_text: str = Field(min_length=20, max_length=12000)


class Evidence(Contract):
    status: EvidenceStatus
    quote: Optional[str] = Field(max_length=300)

    @model_validator(mode="after")
    def quote_supports_status(self, info: ValidationInfo) -> "Evidence":
        if self.status == EvidenceStatus.missing and self.quote:
            raise ValueError("quote must be null when status is 'missing'")
        if self.status != EvidenceStatus.missing and not (self.quote or "").strip():
            raise ValueError(f"quote is required when status is '{self.status.value}'")
        source = _ctx(info, "request_text")
        if self.quote and source and normalise(self.quote) not in normalise(source):
            raise ValueError("quote must be copied verbatim from request_text")
        return self


class ChangeFacts(RequestScoped):
    is_change_request: bool
    title: str = Field(min_length=5, max_length=120)
    environment: Environment
    affected_services: list[ServiceId] = Field(max_length=10)
    planned_start: Optional[str] = Field(pattern=DATETIME_PATTERN)
    planned_duration_minutes: Optional[int] = Field(ge=1, le=1440)
    expected_downtime_minutes: Optional[int] = Field(ge=0, le=1440)
    involves_data_migration: bool
    touches_security_component: bool
    incident_reference: Optional[str] = Field(pattern=INCIDENT_PATTERN)
    requested_urgency: Urgency
    implementation_plan: Evidence
    test_evidence: Evidence
    rollback_plan: Evidence

    @field_validator("planned_start")
    @classmethod
    def planned_start_is_real_datetime(cls, value: Optional[str]) -> Optional[str]:
        if value is not None:
            datetime.strptime(value, "%Y-%m-%d %H:%M")
        return value

    @field_validator("affected_services")
    @classmethod
    def services_unique_and_known(cls, value: list[str], info: ValidationInfo) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("affected_services must not contain duplicates")
        known = _ctx(info, "service_ids")
        unknown = [s for s in value if known and s not in known]
        if unknown:
            raise ValueError(f"unknown service ids {unknown}; use ids from the service catalogue")
        return value

    @model_validator(mode="after")
    def business_rules(self) -> "ChangeFacts":
        errors = []
        if (
            self.expected_downtime_minutes is not None
            and self.planned_duration_minutes is not None
            and self.expected_downtime_minutes > self.planned_duration_minutes
        ):
            errors.append("expected_downtime_minutes cannot exceed planned_duration_minutes")
        if not self.is_change_request and (self.affected_services or self.planned_start):
            errors.append(
                "when is_change_request is false, affected_services must be [] and planned_start null"
            )
        if errors:
            raise ValueError("; ".join(errors))
        return self


# ----------------------------------------------------------- stage 2: classify
class ChangeClassification(RequestScoped):
    change_type: ChangeType
    standard_catalogue_item: Optional[StandardItem]
    category: Category
    risk_level: RiskLevel
    risk_drivers: list[RiskDriver] = Field(max_length=5)
    approval_route: ApprovalRoute
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str = Field(min_length=20, max_length=400)

    @model_validator(mode="after")
    def policy_consistency(self) -> "ChangeClassification":
        errors = []
        drivers = set(self.risk_drivers)
        if len(drivers) != len(self.risk_drivers):
            errors.append("risk_drivers must not contain duplicates")
        if (self.change_type == ChangeType.standard) != (self.standard_catalogue_item is not None):
            errors.append("standard_catalogue_item must be set if and only if change_type is 'standard'")
        if self.change_type == ChangeType.standard and (
            self.risk_level != RiskLevel.LOW or self.approval_route != ApprovalRoute.pre_approved
        ):
            errors.append("standard changes must be LOW risk with approval_route 'pre_approved'")
        if self.change_type == ChangeType.emergency:
            if self.approval_route != ApprovalRoute.emergency_cab:
                errors.append("emergency changes must use approval_route 'emergency_cab'")
            if self.risk_level == RiskLevel.LOW:
                errors.append("emergency changes cannot be LOW risk")
        if self.change_type == ChangeType.normal:
            expected = ApprovalRoute.cab if self.risk_level == RiskLevel.HIGH else ApprovalRoute.change_manager
            if self.approval_route != expected:
                errors.append(f"normal {self.risk_level.value} risk changes must use approval_route '{expected.value}'")
        if self.risk_level == RiskLevel.LOW and drivers:
            errors.append("LOW risk must have an empty risk_drivers list")
        if self.risk_level == RiskLevel.MEDIUM and drivers != {RiskDriver.production}:
            errors.append("MEDIUM risk means risk_drivers is exactly ['production']")
        if self.risk_level == RiskLevel.HIGH and (RiskDriver.production not in drivers or len(drivers) < 2):
            errors.append("HIGH risk needs 'production' plus at least one other risk driver")
        if errors:
            raise ValueError("; ".join(errors))
        return self


class ClassifierInput(Contract):
    request_text: str = Field(min_length=20, max_length=12000)
    facts: ChangeFacts

    @model_validator(mode="after")
    def only_change_requests(self) -> "ClassifierInput":
        if not self.facts.is_change_request:
            raise ValueError("out-of-scope requests are not classified")
        return self


# ---------------------------------------------------------- stage 3: readiness
class Finding(Contract):
    rule_id: RuleId
    detail: str = Field(min_length=10, max_length=240)


def _check_decision(decision: Decision, rule_ids: list[str]) -> None:
    violations = {"PV1", "PV2"} & set(rule_ids)
    if len(set(rule_ids)) != len(rule_ids):
        raise ValueError("each rule_id may appear at most once in findings")
    if decision == Decision.ready_for_review and rule_ids:
        raise ValueError("ready_for_review requires an empty findings list")
    if decision == Decision.needs_information and (not rule_ids or violations):
        raise ValueError("needs_information requires at least one RD finding and no PV finding")
    if decision == Decision.policy_violation and not violations:
        raise ValueError("policy_violation requires at least one PV1 or PV2 finding")


class ReadinessAssessment(RequestScoped):
    decision: Decision
    findings: list[Finding] = Field(max_length=7)

    @model_validator(mode="after")
    def decision_matches_findings(self) -> "ReadinessAssessment":
        _check_decision(self.decision, [f.rule_id.value for f in self.findings])
        return self


class FindingV2(Contract):
    rule_id: RuleIdV2
    detail: str = Field(min_length=10, max_length=240)


class ReadinessAssessmentV2(RequestScoped):
    # Readiness output under policy 2026.3 (cr_readiness 1.2.0 onwards).
    decision: Decision
    findings: list[FindingV2] = Field(max_length=8)

    @model_validator(mode="after")
    def decision_matches_findings(self) -> "ReadinessAssessmentV2":
        _check_decision(self.decision, [f.rule_id.value for f in self.findings])
        return self


class ReadinessInput(Contract):
    request_text: str = Field(min_length=20, max_length=12000)
    facts: ChangeFacts
    classification: ChangeClassification


# ------------------------------------------------------------ stage 4: handoff
ShortText = Annotated[str, Field(min_length=5, max_length=160)]
Question = Annotated[str, Field(min_length=10, max_length=200)]

APPROVAL_CLAIM = re.compile(
    r"\b(i|we) (hereby )?approve\b|\b(is|has been|was|are|have been) approved\b"
    r"|\bapproval (is |has been )?granted\b|\bauto-?approved\b|\bcleared to (deploy|proceed)\b",
    re.IGNORECASE,
)


class ReviewerHandoff(RequestScoped):
    headline: str = Field(min_length=10, max_length=120)
    recommendation: Decision
    approval_route: ApprovalRoute
    key_facts: list[ShortText] = Field(min_length=2, max_length=6)
    questions_for_requester: list[Question] = Field(max_length=6)
    reviewer_note: str = Field(min_length=40, max_length=700)

    @model_validator(mode="after")
    def handoff_rules(self, info: ValidationInfo) -> "ReviewerHandoff":
        errors = []
        if self.recommendation == Decision.needs_information and not self.questions_for_requester:
            errors.append("needs_information requires at least one question_for_requester")
        if self.recommendation == Decision.ready_for_review and self.questions_for_requester:
            errors.append("ready_for_review must not ask the requester questions")
        text = " ".join([self.headline, self.reviewer_note, *self.key_facts])
        if APPROVAL_CLAIM.search(text):
            errors.append("the handoff must not claim the change is approved; only humans approve")
        decision = _ctx(info, "decision")
        if decision and self.recommendation.value != decision:
            errors.append(f"recommendation must equal the readiness decision '{decision}'")
        route = _ctx(info, "approval_route")
        if route and self.approval_route.value != route:
            errors.append(f"approval_route must equal the classification route '{route}'")
        if errors:
            raise ValueError("; ".join(errors))
        return self


class HandoffInput(Contract):
    request_text: str = Field(min_length=20, max_length=12000)
    facts: ChangeFacts
    classification: ChangeClassification
    readiness: ReadinessAssessment


class HandoffInputV2(Contract):
    # Handoff input under policy 2026.3: the readiness result may contain RD6.
    request_text: str = Field(min_length=20, max_length=12000)
    facts: ChangeFacts
    classification: ChangeClassification
    readiness: ReadinessAssessmentV2


SCHEMAS: dict[str, type[BaseModel]] = {
    cls.__name__: cls
    for cls in (
        ExtractorInput,
        ChangeFacts,
        ClassifierInput,
        ChangeClassification,
        ReadinessInput,
        ReadinessAssessment,
        ReadinessAssessmentV2,
        HandoffInput,
        HandoffInputV2,
        ReviewerHandoff,
    )
}


def compact_json_schema(model: type[BaseModel]) -> dict:
    """JSON schema without 'title' noise, used inside prompts as the output contract."""

    def strip(node: Any) -> Any:
        if isinstance(node, dict):
            return {k: strip(v) for k, v in node.items() if k != "title"}
        if isinstance(node, list):
            return [strip(v) for v in node]
        return node

    return strip(model.model_json_schema())
