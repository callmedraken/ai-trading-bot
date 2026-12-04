"""Source-only Portfolio Manager brokerage qualification progression."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class BrokerageQualificationStage(StrEnum):
    NATIVE_CONTAINMENT = "NATIVE_CONTAINMENT"
    METADATA_SCHEMA = "METADATA_SCHEMA"
    ACCOUNT_AND_ORDERS = "ACCOUNT_AND_ORDERS"
    ADOPTION_AND_RECONCILIATION = "ADOPTION_AND_RECONCILIATION"
    READ_ONLY_RISK_PREVIEW = "READ_ONLY_RISK_PREVIEW"
    SUPERVISED_EXECUTION = "SUPERVISED_EXECUTION"


@dataclass(frozen=True, slots=True)
class BrokerageQualificationStep:
    stage: BrokerageQualificationStage
    blocker: str
    evidence: str


def brokerage_qualification_path() -> tuple[BrokerageQualificationStep, ...]:
    """Describe the exact evidence gaps in the disarmed product composition.

    This application has no real provider qualification reader or dispatch
    capability. A synthetic completion receipt cannot advance a provider stage.
    """
    return (
        BrokerageQualificationStep(
            BrokerageQualificationStage.NATIVE_CONTAINMENT,
            "OWNER_NATIVE_CONTAINMENT_REQUIRED",
            "Exact-source owner qualification of synthetic Job, IPC, and "
            "independent worker/listener cleanup.",
        ),
        BrokerageQualificationStep(
            BrokerageQualificationStage.METADATA_SCHEMA,
            "PROVIDER_METADATA_SCHEMA_UNQUALIFIED",
            "Separate reviewed one-shot metadata transport with bounded OAuth "
            "termination and browser/loopback ownership evidence.",
        ),
        BrokerageQualificationStep(
            BrokerageQualificationStage.ACCOUNT_AND_ORDERS,
            "ACCOUNT_ORDER_SCOPE_NOT_QUALIFIED",
            "Selected-account cash, positions, quotes and account-wide open "
            "equity orders, including manual and external orders.",
        ),
        BrokerageQualificationStep(
            BrokerageQualificationStage.ADOPTION_AND_RECONCILIATION,
            "ACCOUNT_RECONCILIATION_NOT_QUALIFIED",
            "Qualified durable order identity, status and cumulative-fill "
            "chronology for the exact selected account.",
        ),
        BrokerageQualificationStep(
            BrokerageQualificationStage.READ_ONLY_RISK_PREVIEW,
            "READ_ONLY_BROKERAGE_OBSERVATION_NOT_QUALIFIED",
            "Fresh reconciled account and price observations, approved market "
            "input and admitted strategy, with independent risk validation.",
        ),
        BrokerageQualificationStep(
            BrokerageQualificationStage.SUPERVISED_EXECUTION,
            "BROKERAGE_EXECUTION_QUALIFICATION_MISSING",
            "Reviewed tool permissions, submission identity and idempotency, "
            "lost-response reconciliation, and explicit operator authority.",
        ),
    )
