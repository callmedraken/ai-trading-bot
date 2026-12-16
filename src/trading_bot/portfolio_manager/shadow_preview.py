"""Disarmed, read-only shadow brokerage adoption and risk preview (Arch 152).

This module adopts explicitly attested Robinhood read-only account-scope
observations into a dedicated shadow-only preview boundary without weakening
PM1/PM2A strict defaults or authorizing dispatch.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid5

from trading_bot.domain import Symbol
from trading_bot.domain._validation import normalize_utc
from trading_bot.portfolio_manager import account_scope_observation as _account_scope
from trading_bot.portfolio_manager import observation as _legacy_observation
from trading_bot.portfolio_manager import risk as _risk
from trading_bot.portfolio_manager.decision import (
    Action,
    DecisionBatch,
    MarketResearchInput,
    Recommendation,
)
from trading_bot.portfolio_manager.models import (
    AccountBinding,
    ObservationCondition,
    ObservationCoverage,
    ObservationProvenance,
    OrderCoverage,
    OrderObservation,
    OrderOwnership,
    PortfolioObservation,
    PositionObservation,
    _frame,
    decimal_multiply,
    decimal_negate,
    decimal_subtract,
    decimal_sum,
)
from trading_bot.portfolio_manager.planning import OrderPlan, plan_preview
from trading_bot.portfolio_manager.risk import (
    RiskCode,
    RiskDisposition,
    RiskEvaluation,
    RiskPolicy,
)
from trading_bot.robinhood_mcp.models import RobinhoodQuoteData

_ZERO = Decimal("0")
_HEX32 = re.compile(r"[0-9a-f]{32}\Z")
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_SHADOW_NAMESPACE = UUID("6c2e483d-27d9-5b42-9c7b-3f56e8c7f192")
_SHADOW_JSON_SCHEMA = "arch152-pm-shadow-account-scope-observation/v1"
_REQUIRED_SHADOW_JSON_KEYS: tuple[str, ...] = (
    "account_payload",
    "portfolio_payload",
    "position_pages",
    "order_pages",
    "observed_at",
)
_ATTESTED_BASE_RISK_CODES = frozenset(
    {RiskCode.ORDER_SCOPE_INCOMPLETE, RiskCode.INCOMPLETE_OBSERVATION}
)

SHADOW_ATTESTED_CAVEATS: tuple[str, ...] = (
    "ORDER_SCOPE_UNQUALIFIED",
    "ACCOUNT_ECHO_ABSENT_ATTESTED",
)


class ShadowPreviewError(ValueError):
    """Fail-closed diagnostic from the disarmed shadow brokerage preview boundary."""


def _require_hex(value: object, pattern: re.Pattern[str], reason: str) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise ShadowPreviewError(reason)
    return value


def _require_utc(value: object, name: str, reason: str) -> datetime:
    if not isinstance(value, datetime):
        raise ShadowPreviewError(reason)
    try:
        return normalize_utc(value, name)
    except (TypeError, ValueError):
        raise ShadowPreviewError(reason) from None


def _require_sequence_of_mappings(
    value: object, reason: str
) -> tuple[Mapping[str, object], ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise ShadowPreviewError(reason)
    items = tuple(value)
    if any(not isinstance(item, Mapping) for item in items):
        raise ShadowPreviewError(reason)
    return items


def _reject_duplicate_json_keys(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ShadowPreviewError("OBSERVATION_JSON_DUPLICATE_KEY")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> object:
    raise ShadowPreviewError(f"OBSERVATION_JSON_CONSTANT_INVALID:{value}")


def _load_strict_json_object(path: Path) -> dict[str, object]:
    """Read a UTF-8 JSON object strictly, rejecting duplicate keys and NaN/Infinity."""
    if not isinstance(path, Path):
        raise ShadowPreviewError("OBSERVATION_JSON_PATH_INVALID")
    try:
        raw_text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise ShadowPreviewError("OBSERVATION_JSON_UNREADABLE") from None
    try:
        parsed = json.loads(
            raw_text,
            object_pairs_hook=_reject_duplicate_json_keys,
            parse_constant=_reject_json_constant,
        )
    except ShadowPreviewError:
        raise
    except (json.JSONDecodeError, TypeError, ValueError, RecursionError):
        raise ShadowPreviewError("OBSERVATION_JSON_INVALID") from None
    if not isinstance(parsed, dict):
        raise ShadowPreviewError("OBSERVATION_JSON_OBJECT_REQUIRED")
    return parsed


def _parse_iso_utc(value: object, *, reason: str) -> datetime:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ShadowPreviewError(reason)
    try:
        parsed = datetime.fromisoformat(value)
        return normalize_utc(parsed, "observed_at")
    except (TypeError, ValueError):
        raise ShadowPreviewError(reason) from None


@dataclass(frozen=True, slots=True)
class ShadowObservationAttestation:
    """Immutable operator attestation for an accepted Q6-class account-scope caveat."""

    account_fingerprint: str
    schema_baseline_attempt_id: str
    account_scope_attempt_id: str
    account_scope_evidence_sha256: str
    account_scope_receipt_sha256: str
    allow_unqualified_order_scope: bool = True
    allow_absent_account_echo: bool = True
    shadow_only: bool = True
    dispatch_authorized: bool = False

    def __post_init__(self) -> None:
        _require_hex(
            self.account_fingerprint, _HEX64, "ATTESTATION_FINGERPRINT_INVALID"
        )
        _require_hex(
            self.schema_baseline_attempt_id,
            _HEX32,
            "ATTESTATION_SCHEMA_BASELINE_ATTEMPT_INVALID",
        )
        _require_hex(
            self.account_scope_attempt_id,
            _HEX32,
            "ATTESTATION_ACCOUNT_SCOPE_ATTEMPT_INVALID",
        )
        _require_hex(
            self.account_scope_evidence_sha256,
            _HEX64,
            "ATTESTATION_EVIDENCE_SHA256_INVALID",
        )
        _require_hex(
            self.account_scope_receipt_sha256,
            _HEX64,
            "ATTESTATION_RECEIPT_SHA256_INVALID",
        )
        if (
            type(self.allow_unqualified_order_scope) is not bool
            or self.allow_unqualified_order_scope is not True
        ):
            raise ShadowPreviewError("ATTESTATION_UNQUALIFIED_ORDER_SCOPE_REQUIRED")
        if (
            type(self.allow_absent_account_echo) is not bool
            or self.allow_absent_account_echo is not True
        ):
            raise ShadowPreviewError("ATTESTATION_ABSENT_ACCOUNT_ECHO_REQUIRED")
        if type(self.shadow_only) is not bool or self.shadow_only is not True:
            raise ShadowPreviewError("ATTESTATION_SHADOW_ONLY_REQUIRED")
        if (
            type(self.dispatch_authorized) is not bool
            or self.dispatch_authorized is not False
        ):
            raise ShadowPreviewError("ATTESTATION_DISPATCH_FORBIDDEN")

    def to_dict(self) -> dict[str, object]:
        """Return a sanitized, JSON-serializable representation."""
        return {
            "account_fingerprint": self.account_fingerprint,
            "schema_baseline_attempt_id": self.schema_baseline_attempt_id,
            "account_scope_attempt_id": self.account_scope_attempt_id,
            "account_scope_evidence_sha256": self.account_scope_evidence_sha256,
            "account_scope_receipt_sha256": self.account_scope_receipt_sha256,
            "allow_unqualified_order_scope": self.allow_unqualified_order_scope,
            "allow_absent_account_echo": self.allow_absent_account_echo,
            "shadow_only": self.shadow_only,
            "dispatch_authorized": self.dispatch_authorized,
        }


def q6_accepted_account_scope_attestation() -> ShadowObservationAttestation:
    """Return the exact accepted Q6 read-only account-scope attestation."""
    return ShadowObservationAttestation(
        account_fingerprint=(
            "f377529245bd1682f382d17b22ac8d55362f7138a4f7fc307593c16847e551cf"
        ),
        schema_baseline_attempt_id="41396c3bfff9422ab9a31de38172396e",
        account_scope_attempt_id="14caf747bc4c4c94a6c6122b3bf19fc6",
        account_scope_evidence_sha256=(
            "ffc42e6cebf9b6063e59f4d2bc805f90b2fc6e7e6be829de2e9dfbf98971bb1d"
        ),
        account_scope_receipt_sha256=(
            "57900e82953253e9f871aa4d76f437892947a1dbc0e5e20a0ba40aa595f5aaa5"
        ),
    )


def _shadow_snapshot_id(
    observation: PortfolioObservation,
    account_binding: AccountBinding,
    attestation: ShadowObservationAttestation,
) -> str:
    material = _frame(
        (
            "arch152-pm-shadow-snapshot/v1",
            str(observation.snapshot_id),
            account_binding.fingerprint,
            attestation.account_fingerprint,
            attestation.schema_baseline_attempt_id,
            attestation.account_scope_attempt_id,
            attestation.account_scope_evidence_sha256,
            attestation.account_scope_receipt_sha256,
            str(attestation.allow_unqualified_order_scope),
            str(attestation.allow_absent_account_echo),
            str(attestation.shadow_only),
            str(attestation.dispatch_authorized),
        )
    )
    return str(uuid5(_SHADOW_NAMESPACE, material))


def _shadow_preview_id(
    snapshot_id: str,
    decision_batch_id: str,
    order_plan: OrderPlan,
) -> str:
    material = _frame(
        (
            "arch152-pm-shadow-preview/v1",
            snapshot_id,
            decision_batch_id,
            str(order_plan.plan_id),
        )
    )
    return str(uuid5(_SHADOW_NAMESPACE, material))


_LIVE_POSITION_ALLOWED_CONDITIONS = frozenset(
    {
        ObservationCondition.ORDER_SCOPE_INCOMPLETE,
        ObservationCondition.ASSET_TYPE_UNKNOWN,
        ObservationCondition.UNKNOWN_ORDER_OWNER,
        ObservationCondition.STALE_PRICE,
        ObservationCondition.BROKER_EQUITY_DIFFERS_FROM_LOCAL,
    }
)


def _live_equity_within_tolerance(
    broker_equity: Decimal,
    local_equity: Decimal,
) -> bool:
    tolerance = max(Decimal("1.00"), abs(broker_equity) * Decimal("0.01"))
    return abs(broker_equity - local_equity) <= tolerance


def _validate_shadow_observation_contract(
    observation: PortfolioObservation,
    account_binding: AccountBinding,
    attestation: ShadowObservationAttestation,
    *,
    allow_live_positions: bool = False,
) -> None:
    if not isinstance(observation, PortfolioObservation):
        raise ShadowPreviewError("OBSERVATION_INVALID")
    if not isinstance(account_binding, AccountBinding):
        raise ShadowPreviewError("ACCOUNT_BINDING_INVALID")
    if not isinstance(attestation, ShadowObservationAttestation):
        raise ShadowPreviewError("ATTESTATION_INVALID")
    if (
        attestation.shadow_only is not True
        or attestation.dispatch_authorized is not False
        or attestation.allow_unqualified_order_scope is not True
        or attestation.allow_absent_account_echo is not True
    ):
        raise ShadowPreviewError("ATTESTATION_INVALID")
    if observation.provenance is not ObservationProvenance.ROBINHOOD_READ_ONLY:
        raise ShadowPreviewError("SHADOW_PROVENANCE_INVALID")
    if (
        observation.coverage.order_scope
        is not OrderCoverage.ROBINHOOD_ACCOUNT_SCOPE_UNQUALIFIED
    ):
        raise ShadowPreviewError("SHADOW_ORDER_SCOPE_INVALID")
    if account_binding.fingerprint != attestation.account_fingerprint:
        raise ShadowPreviewError("ACCOUNT_BINDING_MISMATCH")
    if observation.account_fingerprint != attestation.account_fingerprint:
        raise ShadowPreviewError("OBSERVATION_ACCOUNT_MISMATCH")
    if observation.observed_account_fingerprint != attestation.account_fingerprint:
        raise ShadowPreviewError("OBSERVED_ACCOUNT_MISMATCH")
    if allow_live_positions:
        if ObservationCondition.ORDER_SCOPE_INCOMPLETE not in observation.conditions:
            raise ShadowPreviewError(
                "UNATTESTED_OBSERVATION_CONDITIONS:MISSING_ORDER_SCOPE_CONDITION"
            )
        extra = tuple(
            condition.value
            for condition in observation.conditions
            if condition not in _LIVE_POSITION_ALLOWED_CONDITIONS
        )
        if extra:
            raise ShadowPreviewError(
                f"UNATTESTED_OBSERVATION_CONDITIONS:{','.join(extra)}"
            )
    elif observation.conditions != (ObservationCondition.ORDER_SCOPE_INCOMPLETE,):
        extra = tuple(
            condition.value
            for condition in observation.conditions
            if condition is not ObservationCondition.ORDER_SCOPE_INCOMPLETE
        )
        detail = ",".join(extra) if extra else "MISSING_ORDER_SCOPE_CONDITION"
        raise ShadowPreviewError(f"UNATTESTED_OBSERVATION_CONDITIONS:{detail}")
    if (
        not observation.coverage.account_bound
        or not observation.coverage.portfolio_complete
        or not observation.coverage.positions_complete
        or not observation.coverage.quotes_complete
        or not observation.coverage.pagination_complete
    ):
        raise ShadowPreviewError("OBSERVATION_COVERAGE_INCOMPLETE")
    equity_valid = (
        observation.broker_reported_equity is not None
        and observation.locally_computed_equity is not None
        and (
            _live_equity_within_tolerance(
                observation.broker_reported_equity,
                observation.locally_computed_equity,
            )
            if allow_live_positions
            else observation.broker_reported_equity
            == observation.locally_computed_equity
        )
    )
    if (
        observation.cash is None
        or observation.cash < _ZERO
        or not equity_valid
        or observation.buying_power is None
        or observation.buying_power < _ZERO
        or observation.unleveraged_buying_power is None
        or observation.unleveraged_buying_power < _ZERO
        or not observation.valuation_complete
    ):
        raise ShadowPreviewError("OBSERVATION_VALUATION_INVALID")
    if not observation.positions:
        if observation.broker_reported_equity != observation.cash:
            raise ShadowPreviewError("CASH_ONLY_EQUITY_MISMATCH")
        if observation.broker_reported_position_value not in (None, _ZERO):
            raise ShadowPreviewError("CASH_ONLY_POSITION_VALUE_MISMATCH")


@dataclass(frozen=True, slots=True)
class ShadowPortfolioSnapshot:
    """Account-bound, disarmed shadow snapshot for read-only risk preview."""

    snapshot_id: str
    observation: PortfolioObservation
    account_binding: AccountBinding
    attestation: ShadowObservationAttestation
    adopted_at: datetime
    attested_scope_caveats: tuple[str, ...] = SHADOW_ATTESTED_CAVEATS
    shadow_only: bool = True
    dispatch_authorized: bool = False
    allow_live_positions: bool = False

    def __post_init__(self) -> None:
        _validate_shadow_observation_contract(
            self.observation,
            self.account_binding,
            self.attestation,
            allow_live_positions=self.allow_live_positions,
        )
        if type(self.shadow_only) is not bool or self.shadow_only is not True:
            raise ShadowPreviewError("SHADOW_SNAPSHOT_SHADOW_ONLY_REQUIRED")
        if (
            type(self.dispatch_authorized) is not bool
            or self.dispatch_authorized is not False
        ):
            raise ShadowPreviewError("SHADOW_SNAPSHOT_DISPATCH_FORBIDDEN")
        adopted_utc = _require_utc(self.adopted_at, "adopted_at", "ADOPTED_AT_INVALID")
        object.__setattr__(self, "adopted_at", adopted_utc)
        caveats = tuple(self.attested_scope_caveats)
        if caveats != SHADOW_ATTESTED_CAVEATS:
            raise ShadowPreviewError("SHADOW_ATTESTED_CAVEATS_INVALID")
        object.__setattr__(self, "attested_scope_caveats", caveats)
        expected_id = _shadow_snapshot_id(
            self.observation, self.account_binding, self.attestation
        )
        if not isinstance(self.snapshot_id, str) or self.snapshot_id != expected_id:
            raise ShadowPreviewError("SHADOW_SNAPSHOT_ID_MISMATCH")


@dataclass(frozen=True, slots=True)
class ShadowRiskPreview:
    """Disarmed shadow risk evaluation and dependency-ordered preview plan."""

    preview_id: str
    shadow_snapshot: ShadowPortfolioSnapshot
    decision_batch_id: str
    evaluations: tuple[RiskEvaluation, ...]
    order_plan: OrderPlan
    attested_scope_caveats: tuple[str, ...] = SHADOW_ATTESTED_CAVEATS
    shadow_only: bool = True
    preview_only: bool = True
    dispatch_authorized: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.shadow_snapshot, ShadowPortfolioSnapshot):
            raise ShadowPreviewError("SHADOW_SNAPSHOT_INVALID")
        if (
            not isinstance(self.decision_batch_id, str)
            or not self.decision_batch_id.strip()
        ):
            raise ShadowPreviewError("DECISION_BATCH_ID_INVALID")
        if not isinstance(self.order_plan, OrderPlan):
            raise ShadowPreviewError("ORDER_PLAN_INVALID")
        if self.order_plan.preview_only is not True:
            raise ShadowPreviewError("ORDER_PLAN_PREVIEW_ONLY_REQUIRED")
        if self.order_plan.dispatch_authorized is not False:
            raise ShadowPreviewError("ORDER_PLAN_DISPATCH_FORBIDDEN")
        if (
            self.order_plan.account_fingerprint
            != self.shadow_snapshot.account_binding.fingerprint
            or self.order_plan.portfolio_snapshot_id
            != self.shadow_snapshot.observation.snapshot_id
            or str(self.order_plan.decision_batch_id) != self.decision_batch_id
        ):
            raise ShadowPreviewError("ORDER_PLAN_BINDING_MISMATCH")
        evaluations = tuple(self.evaluations)
        if any(not isinstance(item, RiskEvaluation) for item in evaluations):
            raise ShadowPreviewError("EVALUATIONS_INVALID")
        if any(
            item.preview_only is not True or item.dispatch_authorized is not False
            for item in evaluations
        ):
            raise ShadowPreviewError("EVALUATION_NOT_DISARMED")
        object.__setattr__(self, "evaluations", evaluations)
        caveats = tuple(self.attested_scope_caveats)
        if (
            caveats != SHADOW_ATTESTED_CAVEATS
            or caveats != self.shadow_snapshot.attested_scope_caveats
        ):
            raise ShadowPreviewError("SHADOW_ATTESTED_CAVEATS_INVALID")
        object.__setattr__(self, "attested_scope_caveats", caveats)
        if type(self.shadow_only) is not bool or self.shadow_only is not True:
            raise ShadowPreviewError("SHADOW_PREVIEW_SHADOW_ONLY_REQUIRED")
        if type(self.preview_only) is not bool or self.preview_only is not True:
            raise ShadowPreviewError("SHADOW_PREVIEW_PREVIEW_ONLY_REQUIRED")
        if (
            type(self.dispatch_authorized) is not bool
            or self.dispatch_authorized is not False
        ):
            raise ShadowPreviewError("SHADOW_PREVIEW_DISPATCH_FORBIDDEN")
        expected_id = _shadow_preview_id(
            self.shadow_snapshot.snapshot_id,
            self.decision_batch_id,
            self.order_plan,
        )
        if not isinstance(self.preview_id, str) or self.preview_id != expected_id:
            raise ShadowPreviewError("SHADOW_PREVIEW_ID_MISMATCH")


def _order_ownership(
    placed_agent: str,
    agent_initiated: bool | None,
    *,
    is_known_bot_order: bool = False,
) -> OrderOwnership:
    """Classify unambiguous manual external orders and locally verified bot orders."""
    if placed_agent.casefold() == "manual" and agent_initiated in (None, False):
        return OrderOwnership.EXTERNAL
    if is_known_bot_order:
        return OrderOwnership.BOT
    return OrderOwnership.UNKNOWN


def build_shadow_observation_from_account_scope_payloads(
    *,
    account_payload: Mapping[str, object],
    portfolio_payload: Mapping[str, object],
    position_pages: Sequence[Mapping[str, object]],
    order_pages: Sequence[Mapping[str, object]],
    quote_payloads: Sequence[Mapping[str, object]] = (),
    selected_account_fingerprint: str,
    observed_at: datetime,
    attestation: ShadowObservationAttestation,
    allow_missing_position_cursor: bool = True,
    allow_missing_order_cursor: bool = True,
    known_bot_broker_order_ids: Collection[str] | None = None,
) -> PortfolioObservation:
    """Build a pure in-memory shadow PortfolioObservation from read-only payloads."""
    if not isinstance(attestation, ShadowObservationAttestation):
        raise ShadowPreviewError("ATTESTATION_INVALID")
    fingerprint = _require_hex(
        selected_account_fingerprint, _HEX64, "FINGERPRINT_INVALID"
    )
    if fingerprint != attestation.account_fingerprint:
        raise ShadowPreviewError("ATTESTATION_ACCOUNT_MISMATCH")
    stamp = _require_utc(observed_at, "observed_at", "OBSERVED_AT_INVALID")
    if (
        type(allow_missing_position_cursor) is not bool
        or type(allow_missing_order_cursor) is not bool
    ):
        raise ShadowPreviewError("CURSOR_OPTION_INVALID")
    if not isinstance(account_payload, Mapping):
        raise ShadowPreviewError("ACCOUNT_RESPONSE_INVALID")
    if not isinstance(portfolio_payload, Mapping):
        raise ShadowPreviewError("PORTFOLIO_RESPONSE_INVALID")
    pos_pages = _require_sequence_of_mappings(
        position_pages, "POSITION_COLLECTION_INVALID"
    )
    ord_pages = _require_sequence_of_mappings(order_pages, "ORDER_COLLECTION_INVALID")
    q_payloads = _require_sequence_of_mappings(quote_payloads, "QUOTE_RESPONSE_INVALID")

    if not pos_pages:
        raise ShadowPreviewError("POSITION_COLLECTION_INVALID")
    if len(pos_pages) > _account_scope._MAX_POSITION_PAGES:
        raise ShadowPreviewError("POSITION_PAGE_LIMIT_EXCEEDED")
    if not ord_pages:
        raise ShadowPreviewError("ORDER_COLLECTION_INVALID")
    if len(ord_pages) > _account_scope._MAX_ORDER_PAGES:
        raise ShadowPreviewError("ORDER_PAGE_LIMIT_EXCEEDED")
    if len(q_payloads) > _account_scope._MAX_QUOTE_CALLS:
        raise ShadowPreviewError("QUOTE_BUDGET_EXCEEDED")

    try:
        raw_account_number, _account_count, _eligible_count = (
            _account_scope.select_account(account_payload, fingerprint)
        )
    except _account_scope.AccountScopeObservationError as error:
        raise ShadowPreviewError(error.reason) from None

    # Validate portfolio envelope, optional account echo, and USD amounts.
    try:
        portfolio_root = _account_scope._data(
            portfolio_payload, "PORTFOLIO_RESPONSE_INVALID"
        )
        _account_scope._account_echo(portfolio_root, raw_account_number)
    except _account_scope.AccountScopeObservationError as error:
        raise ShadowPreviewError(error.reason) from None

    try:
        portfolio_facts = _legacy_observation._portfolio_values(portfolio_payload)
    except Exception:
        raise ShadowPreviewError("PORTFOLIO_VALUES_INVALID") from None

    total_value, cash, equity_value, buying_power, unleveraged_buying_power = (
        portfolio_facts
    )

    # Parse position pages with optional echo checks and bounded pagination.
    pagination_complete = True
    parsed_position_facts: list[_account_scope._PositionFact] = []
    seen_position_symbols: set[str] = set()
    seen_position_cursors: set[str] = set()
    position_count = 0

    for page_index, page in enumerate(pos_pages):
        try:
            root, rows, page_facts, page_cursor = _account_scope._parsed_position_page(
                page, allow_missing_cursor=allow_missing_position_cursor
            )
            _account_scope._account_echo(root, raw_account_number)
            _account_scope._rows_echo(rows, raw_account_number)
        except _account_scope.AccountScopeObservationError as error:
            raise ShadowPreviewError(error.reason) from None
        if position_count + len(rows) > _account_scope._MAX_POSITION_ROWS:
            raise ShadowPreviewError("POSITION_ROW_LIMIT_EXCEEDED")
        for fact in page_facts:
            symbol_text = str(fact[0])
            if symbol_text in seen_position_symbols:
                raise ShadowPreviewError("POSITION_SYMBOL_DUPLICATE")
            seen_position_symbols.add(symbol_text)
        parsed_position_facts.extend(page_facts)
        position_count += len(rows)
        is_last = page_index == len(pos_pages) - 1
        if not is_last:
            if page_cursor is None:
                raise ShadowPreviewError("CURSOR_INVALID")
            if page_cursor in seen_position_cursors:
                raise ShadowPreviewError("CURSOR_REPEATED")
            seen_position_cursors.add(page_cursor)
        elif page_cursor is not None:
            if page_cursor in seen_position_cursors:
                raise ShadowPreviewError("CURSOR_REPEATED")
            pagination_complete = False

    # Parse unfiltered ordinary-equity order pages (no placed_agent filter).
    parsed_order_facts: list[_account_scope._AccountScopeOrderFact] = []
    seen_order_ids: set[str] = set()
    seen_execution_ids: set[str] = set()
    seen_order_cursors: set[str] = set()
    order_count = 0

    for page_index, page in enumerate(ord_pages):
        try:
            root = _account_scope._data(page, "ORDER_COLLECTION_INVALID")
            raw_orders = root.get("orders")
            if not isinstance(raw_orders, list):
                raise _account_scope.AccountScopeObservationError(
                    "ORDER_COLLECTION_INVALID"
                )
            if order_count + len(raw_orders) > _account_scope._MAX_ORDER_ROWS:
                raise _account_scope.AccountScopeObservationError(
                    "ORDER_ROW_LIMIT_EXCEEDED"
                )
            orders, page_cursor, _echo = _account_scope._order_page(
                page,
                raw_account_number,
                allow_missing_cursor=allow_missing_order_cursor,
            )
            if len(orders) != len(raw_orders):
                raise _account_scope.AccountScopeObservationError("ORDER_PARSE_INVALID")
            for fact in orders:
                _account_scope._validate_order(fact, seen_order_ids, seen_execution_ids)
        except _account_scope.AccountScopeObservationError as error:
            raise ShadowPreviewError(error.reason) from None
        parsed_order_facts.extend(orders)
        order_count += len(orders)
        is_last = page_index == len(ord_pages) - 1
        if not is_last:
            if page_cursor is None:
                raise ShadowPreviewError("CURSOR_INVALID")
            if page_cursor in seen_order_cursors:
                raise ShadowPreviewError("CURSOR_REPEATED")
            seen_order_cursors.add(page_cursor)
        elif page_cursor is not None:
            if page_cursor in seen_order_cursors:
                raise ShadowPreviewError("CURSOR_REPEATED")
            pagination_complete = False

    # Parse quote payloads with optional account echo checks.
    expected_symbols = tuple(str(fact[0]) for fact in parsed_position_facts)
    quote_facts: dict[str, RobinhoodQuoteData] = {}
    for quote_payload in q_payloads:
        try:
            quote_root = _account_scope._data(quote_payload, "QUOTE_RESPONSE_INVALID")
            _account_scope._account_echo(quote_root, raw_account_number)
            mapped = _account_scope._quote_map(quote_payload, expected_symbols)
        except _account_scope.AccountScopeObservationError as error:
            raise ShadowPreviewError(error.reason) from None
        for symbol_text, quote in mapped.items():
            if symbol_text in quote_facts:
                raise ShadowPreviewError("QUOTE_SYMBOL_DUPLICATE")
            if not isinstance(quote, RobinhoodQuoteData):
                raise ShadowPreviewError("QUOTE_RESPONSE_INVALID")
            quote_facts[symbol_text] = quote

    positions: list[PositionObservation] = []
    conditions: list[ObservationCondition] = []
    quotes_complete = True
    for (
        symbol,
        quantity,
        available_to_sell,
        average_cost,
        classification,
        supported,
    ) in parsed_position_facts:
        quote = quote_facts.get(str(symbol))
        price: Decimal | None = None
        price_at: datetime | None = None
        if quote is None or quote.state != "active" or quote.has_traded is not True:
            quotes_complete = False
            conditions.append(ObservationCondition.MISSING_PRICE)
        else:
            try:
                candidate_price, candidate_timestamp = quote.current_trade_candidate()
                normalized_timestamp = normalize_utc(
                    candidate_timestamp, "quote timestamp"
                )
            except Exception:
                raise ShadowPreviewError("QUOTE_RESPONSE_INVALID") from None
            if not candidate_price.is_finite() or candidate_price <= _ZERO:
                quotes_complete = False
                conditions.append(ObservationCondition.MISSING_PRICE)
            else:
                price = candidate_price
                price_at = normalized_timestamp
                if price_at > stamp or stamp - price_at > _account_scope._MAX_QUOTE_AGE:
                    conditions.append(ObservationCondition.STALE_PRICE)
        positions.append(
            PositionObservation(
                symbol=symbol,
                quantity=quantity,
                available_to_sell=available_to_sell,
                average_cost=average_cost,
                current_price=price,
                price_observed_at=price_at,
                supported=supported,
                position_type=classification,
            )
        )

    known_ids = (
        frozenset(known_bot_broker_order_ids)
        if known_bot_broker_order_ids is not None
        else frozenset()
    )
    orders_tuple = tuple(
        OrderObservation(
            order_id=fact.order.order_id,
            symbol=fact.order.symbol,
            side=fact.order.side.value,
            state=fact.order.state,
            quantity=fact.order.quantity,
            filled_quantity=fact.order.cumulative_quantity,
            created_at=fact.order.created_at,
            ownership=_order_ownership(
                fact.order.placed_agent,
                fact.agent_initiated,
                is_known_bot_order=(fact.order.order_id in known_ids),
            ),
        )
        for fact in sorted(
            parsed_order_facts,
            key=lambda item: (item.order.created_at, item.order.order_id),
        )
    )

    portfolio_complete = (
        total_value is not None
        and cash is not None
        and buying_power is not None
        and unleveraged_buying_power is not None
    )
    coverage = ObservationCoverage(
        account_bound=True,
        portfolio_complete=portfolio_complete,
        positions_complete=True,
        quotes_complete=quotes_complete,
        pagination_complete=pagination_complete,
        order_scope=OrderCoverage.ROBINHOOD_ACCOUNT_SCOPE_UNQUALIFIED,
    )
    return PortfolioObservation(
        observed_at=stamp,
        account_fingerprint=fingerprint,
        observed_account_fingerprint=fingerprint,
        broker_reported_equity=total_value,
        broker_reported_position_value=equity_value,
        cash=cash,
        buying_power=buying_power,
        unleveraged_buying_power=unleveraged_buying_power,
        positions=tuple(positions),
        orders=orders_tuple,
        coverage=coverage,
        provenance=ObservationProvenance.ROBINHOOD_READ_ONLY,
        conditions=tuple(conditions),
    )


def adopt_shadow_observation(
    observation: PortfolioObservation,
    account_binding: AccountBinding,
    *,
    attestation: ShadowObservationAttestation,
    as_of: datetime,
    maximum_observation_age: timedelta = timedelta(minutes=5),
    allow_live_positions: bool = False,
) -> ShadowPortfolioSnapshot:
    """Adopt an attested read-only account-scope observation for shadow preview only."""
    _validate_shadow_observation_contract(
        observation,
        account_binding,
        attestation,
        allow_live_positions=allow_live_positions,
    )
    if not isinstance(
        maximum_observation_age, timedelta
    ) or maximum_observation_age <= timedelta(0):
        raise ShadowPreviewError("MAX_OBSERVATION_AGE_INVALID")
    stamp = _require_utc(as_of, "as_of", "AS_OF_INVALID")
    if stamp < observation.observed_at:
        raise ShadowPreviewError("OBSERVATION_FROM_FUTURE")
    if stamp - observation.observed_at > maximum_observation_age:
        raise ShadowPreviewError("STALE_OBSERVATION")

    snapshot_id = _shadow_snapshot_id(observation, account_binding, attestation)
    return ShadowPortfolioSnapshot(
        snapshot_id=snapshot_id,
        observation=observation,
        account_binding=account_binding,
        attestation=attestation,
        adopted_at=stamp,
        attested_scope_caveats=SHADOW_ATTESTED_CAVEATS,
        shadow_only=True,
        dispatch_authorized=False,
        allow_live_positions=allow_live_positions,
    )


def load_shadow_observation_from_json(
    path: str | Path,
    *,
    account_binding: AccountBinding,
    attestation: ShadowObservationAttestation,
) -> PortfolioObservation:
    """Load and strictly validate a shadow observation from a JSON file."""
    if not isinstance(account_binding, AccountBinding):
        raise ShadowPreviewError("ACCOUNT_BINDING_INVALID")
    if not isinstance(attestation, ShadowObservationAttestation):
        raise ShadowPreviewError("ATTESTATION_INVALID")
    if account_binding.fingerprint != attestation.account_fingerprint:
        raise ShadowPreviewError("ACCOUNT_BINDING_MISMATCH")
    if not isinstance(path, (str, Path)) or not str(path).strip():
        raise ShadowPreviewError("OBSERVATION_JSON_PATH_INVALID")

    payload = _load_strict_json_object(Path(path))
    if payload.get("schema") != _SHADOW_JSON_SCHEMA:
        raise ShadowPreviewError("OBSERVATION_JSON_SCHEMA_INVALID")
    for required_key in _REQUIRED_SHADOW_JSON_KEYS:
        if required_key not in payload:
            raise ShadowPreviewError(f"OBSERVATION_JSON_FIELD_MISSING:{required_key}")

    for fp_key in ("account_fingerprint", "selected_account_fingerprint"):
        if fp_key in payload:
            raw_fp = payload[fp_key]
            if not isinstance(raw_fp, str) or raw_fp != account_binding.fingerprint:
                raise ShadowPreviewError("OBSERVATION_JSON_ACCOUNT_MISMATCH")

    observed_at = _parse_iso_utc(
        payload["observed_at"],
        reason="OBSERVED_AT_INVALID",
    )
    quote_payloads = payload.get("quote_payloads", ())
    allow_missing_position_cursor = payload.get(
        "allow_missing_position_cursor",
        True,
    )
    allow_missing_order_cursor = payload.get(
        "allow_missing_order_cursor",
        True,
    )

    return build_shadow_observation_from_account_scope_payloads(
        account_payload=payload["account_payload"],  # type: ignore[arg-type]
        portfolio_payload=payload["portfolio_payload"],  # type: ignore[arg-type]
        position_pages=payload["position_pages"],  # type: ignore[arg-type]
        order_pages=payload["order_pages"],  # type: ignore[arg-type]
        quote_payloads=quote_payloads,  # type: ignore[arg-type]
        selected_account_fingerprint=account_binding.fingerprint,
        observed_at=observed_at,
        attestation=attestation,
        allow_missing_position_cursor=allow_missing_position_cursor,  # type: ignore[arg-type]
        allow_missing_order_cursor=allow_missing_order_cursor,  # type: ignore[arg-type]
    )


class ShadowObservationSource:
    """Single-source shadow observation adapter (snapshot, JSON, or callback)."""

    def __init__(
        self,
        *,
        account_binding: AccountBinding,
        attestation: ShadowObservationAttestation | None = None,
        snapshot: ShadowPortfolioSnapshot | None = None,
        observation_json_path: str | Path | None = None,
        provider_callback: (
            Callable[[], PortfolioObservation | ShadowPortfolioSnapshot] | None
        ) = None,
        clock: Callable[[], datetime] | None = None,
        maximum_observation_age: timedelta = timedelta(minutes=5),
        allow_live_positions: bool = False,
    ) -> None:
        if not isinstance(account_binding, AccountBinding):
            raise ShadowPreviewError("ACCOUNT_BINDING_INVALID")
        resolved_attestation = (
            q6_accepted_account_scope_attestation()
            if attestation is None
            else attestation
        )
        if not isinstance(resolved_attestation, ShadowObservationAttestation):
            raise ShadowPreviewError("ATTESTATION_INVALID")
        if account_binding.fingerprint != resolved_attestation.account_fingerprint:
            raise ShadowPreviewError("ACCOUNT_BINDING_MISMATCH")
        if clock is not None and not callable(clock):
            raise ShadowPreviewError("CLOCK_INVALID")
        if not isinstance(
            maximum_observation_age, timedelta
        ) or maximum_observation_age <= timedelta(0):
            raise ShadowPreviewError("MAX_OBSERVATION_AGE_INVALID")

        provided_count = sum(
            item is not None
            for item in (snapshot, observation_json_path, provider_callback)
        )
        if provided_count != 1:
            raise ShadowPreviewError("SHADOW_OBSERVATION_SOURCE_INVALID")

        self._account_binding = account_binding
        self._attestation = resolved_attestation
        self._clock = clock
        self._maximum_observation_age = maximum_observation_age
        self._allow_live_positions = bool(allow_live_positions)
        self._static_observation: PortfolioObservation | None = None
        self._provider_callback: (
            Callable[[], PortfolioObservation | ShadowPortfolioSnapshot] | None
        ) = None

        if snapshot is not None:
            if not isinstance(snapshot, ShadowPortfolioSnapshot):
                raise ShadowPreviewError("SHADOW_SNAPSHOT_INVALID")
            if snapshot.account_binding != account_binding:
                raise ShadowPreviewError("ACCOUNT_BINDING_MISMATCH")
            if snapshot.attestation != resolved_attestation:
                raise ShadowPreviewError("ATTESTATION_INVALID")
            _validate_shadow_observation_contract(
                snapshot.observation,
                account_binding,
                resolved_attestation,
                allow_live_positions=(
                    self._allow_live_positions or snapshot.allow_live_positions
                ),
            )
            self._static_observation = snapshot.observation
        elif observation_json_path is not None:
            self._static_observation = load_shadow_observation_from_json(
                observation_json_path,
                account_binding=account_binding,
                attestation=resolved_attestation,
            )
        else:
            if not callable(provider_callback):
                raise ShadowPreviewError("SHADOW_OBSERVATION_CALLBACK_INVALID")
            self._provider_callback = provider_callback

    @property
    def account_binding(self) -> AccountBinding:
        return self._account_binding

    @property
    def attestation(self) -> ShadowObservationAttestation:
        return self._attestation

    def observe(self) -> PortfolioObservation:
        """Return a contract-validated shadow observation from the configured source."""
        if self._provider_callback is not None:
            result = self._provider_callback()
            if isinstance(result, ShadowPortfolioSnapshot):
                if result.account_binding != self._account_binding:
                    raise ShadowPreviewError("ACCOUNT_BINDING_MISMATCH")
                if result.attestation != self._attestation:
                    raise ShadowPreviewError("ATTESTATION_INVALID")
                _validate_shadow_observation_contract(
                    result.observation,
                    self._account_binding,
                    self._attestation,
                    allow_live_positions=(
                        self._allow_live_positions or result.allow_live_positions
                    ),
                )
                return result.observation
            if isinstance(result, PortfolioObservation):
                _validate_shadow_observation_contract(
                    result,
                    self._account_binding,
                    self._attestation,
                    allow_live_positions=self._allow_live_positions,
                )
                as_of = self._clock() if self._clock is not None else datetime.now(UTC)
                adopted = adopt_shadow_observation(
                    result,
                    self._account_binding,
                    attestation=self._attestation,
                    as_of=as_of,
                    maximum_observation_age=self._maximum_observation_age,
                    allow_live_positions=self._allow_live_positions,
                )
                return adopted.observation
            raise ShadowPreviewError("OBSERVATION_INVALID")

        assert self._static_observation is not None
        _validate_shadow_observation_contract(
            self._static_observation,
            self._account_binding,
            self._attestation,
            allow_live_positions=self._allow_live_positions,
        )
        return self._static_observation


def _shadow_base_codes(
    observation: PortfolioObservation,
    research: MarketResearchInput,
    batch: DecisionBatch,
    recommendation: Recommendation,
    policy: RiskPolicy,
    decision_at: datetime,
    *,
    allow_live_positions: bool = False,
) -> list[RiskCode]:
    """Run PM1 base risk checks, waiving attested order-scope codes."""
    codes = _risk._base_codes(
        observation, research, batch, recommendation, policy, decision_at
    )
    waived = set(_ATTESTED_BASE_RISK_CODES)
    if allow_live_positions:
        waived.add(RiskCode.ORDER_OWNERSHIP_UNKNOWN)
        if not any(item.supported is False for item in observation.positions):
            waived.add(RiskCode.UNSUPPORTED_ASSET)
        if (
            observation.cash is not None
            and observation.locally_computed_equity is not None
            and observation.broker_reported_equity is not None
            and _live_equity_within_tolerance(
                observation.broker_reported_equity,
                observation.locally_computed_equity,
            )
        ):
            waived.add(RiskCode.INCOMPLETE_VALUATION)
    return [code for code in codes if code not in waived]


def _evaluate_shadow_one(
    observation: PortfolioObservation,
    research: MarketResearchInput,
    batch: DecisionBatch,
    recommendation: Recommendation,
    policy: RiskPolicy,
    decision_at: datetime,
    *,
    current_quantities: dict[Symbol, Decimal],
    current_exposure: list[Decimal],
    local_equity: Decimal | None,
    starting_cash: Decimal | None,
    available_cash: Decimal | None,
    buy_budget: Decimal | None,
    reserved_buy_cash: list[Decimal],
    allow_live_positions: bool = False,
) -> RiskEvaluation:
    if recommendation.action in {Action.HOLD, Action.NO_ACTION}:
        return RiskEvaluation(
            recommendation.recommendation_id,
            recommendation.symbol,
            RiskDisposition.NO_ORDER,
            (RiskCode.NO_ORDER_REQUESTED,),
            None,
            None,
            _ZERO,
            _ZERO,
            _ZERO,
            _ZERO,
        )
    codes = _shadow_base_codes(
        observation,
        research,
        batch,
        recommendation,
        policy,
        decision_at,
        allow_live_positions=allow_live_positions,
    )
    position = next(
        (
            item
            for item in observation.positions
            if item.symbol == recommendation.symbol
        ),
        None,
    )
    if any(
        order.symbol == recommendation.symbol and order.pending
        for order in observation.orders
    ):
        codes.append(RiskCode.PENDING_ORDER_CONFLICT)
    price, quote_at, price_error = _risk._price_for(
        observation, research, recommendation.symbol, policy
    )
    if price_error is not None:
        codes.append(price_error)
    if quote_at is not None and (
        quote_at > decision_at or decision_at - quote_at > policy.maximum_quote_age
    ):
        codes.append(RiskCode.STALE_PRICE)
    if not recommendation.evidence_available:
        codes.append(RiskCode.RECOMMENDATION_EVIDENCE_UNAVAILABLE)

    current = current_quantities.get(recommendation.symbol, _ZERO)
    target = recommendation.target_quantity
    order_side: str | None = None
    order_quantity = _ZERO
    gross = _ZERO
    slippage = _ZERO
    commission = _ZERO
    disposition = RiskDisposition.BLOCKED

    if target is None or target < _ZERO:
        codes.append(RiskCode.INVALID_TARGET_QUANTITY)
    elif recommendation.action is Action.SELL and (target != _ZERO or current <= _ZERO):
        codes.append(RiskCode.INVALID_TARGET_QUANTITY)
    elif recommendation.action is Action.REDUCE and not (_ZERO < target < current):
        codes.append(RiskCode.INVALID_TARGET_QUANTITY)
    elif recommendation.action is Action.BUY and target <= current:
        codes.append(RiskCode.INVALID_TARGET_QUANTITY)
    elif recommendation.action is Action.REBALANCE and target == current:
        return RiskEvaluation(
            recommendation.recommendation_id,
            recommendation.symbol,
            RiskDisposition.NO_ORDER,
            (RiskCode.NO_ORDER_REQUESTED,),
            price,
            None,
            _ZERO,
            _ZERO,
            _ZERO,
            _ZERO,
        )
    elif target is not None and target != current:
        quantity_delta = decimal_subtract(target, current)
        order_quantity = (
            quantity_delta if quantity_delta > _ZERO else quantity_delta.copy_abs()
        )
        order_side = "BUY" if quantity_delta > _ZERO else "SELL"
        if price is None:
            codes.append(RiskCode.PRICE_UNAVAILABLE)
        else:
            gross = decimal_multiply(order_quantity, price)
            slippage = decimal_multiply(gross, policy.slippage_rate)
            commission = policy.estimated_commission
            if (
                policy.maximum_order_notional is not None
                and gross > policy.maximum_order_notional
            ):
                codes.append(RiskCode.MAX_ORDER_NOTIONAL)
            if order_side == "SELL":
                available = _ZERO if position is None else position.available_to_sell
                if order_quantity > available:
                    codes.append(RiskCode.AVAILABLE_TO_SELL)
                if gross <= decimal_sum([slippage, commission]):
                    codes.append(RiskCode.SELL_COST_FLOOR)
            else:
                if (
                    starting_cash is None
                    or observation.unleveraged_buying_power is None
                    or observation.buying_power is None
                ):
                    codes.append(RiskCode.MISSING_UNLEVERAGED_BUYING_POWER)
                elif buy_budget is None or available_cash is None:
                    codes.append(RiskCode.INSUFFICIENT_CASH)
                else:
                    outflow = decimal_sum([gross, slippage, commission])
                    projected_reserved = decimal_sum([reserved_buy_cash[0], outflow])
                    if projected_reserved > buy_budget:
                        codes.append(RiskCode.INSUFFICIENT_CASH)
                        if projected_reserved <= available_cash:
                            codes.append(RiskCode.CASH_RESERVE)
                    if projected_reserved > observation.unleveraged_buying_power:
                        codes.append(RiskCode.INSUFFICIENT_UNLEVERAGED_BUYING_POWER)
                    if projected_reserved > observation.buying_power:
                        codes.append(RiskCode.INSUFFICIENT_UNLEVERAGED_BUYING_POWER)
                if local_equity is None:
                    codes.append(RiskCode.INCOMPLETE_VALUATION)
                else:
                    resulting_value = decimal_multiply(target, price)
                    max_position_value = decimal_multiply(
                        local_equity, policy.maximum_position_weight
                    )
                    projected_exposure = decimal_sum(
                        [current_exposure[0], decimal_multiply(order_quantity, price)]
                    )
                    max_exposure = decimal_multiply(
                        local_equity, policy.maximum_total_exposure_weight
                    )
                    if resulting_value > max_position_value:
                        codes.append(RiskCode.MAX_POSITION_WEIGHT)
                    if projected_exposure > max_exposure:
                        codes.append(RiskCode.MAX_TOTAL_EXPOSURE_WEIGHT)
            if not codes:
                disposition = RiskDisposition.PREVIEW_APPROVED
                if order_side == "BUY":
                    reserved_buy_cash[0] = decimal_sum(
                        [reserved_buy_cash[0], gross, slippage, commission]
                    )
                delta_exposure = decimal_multiply(order_quantity, price)
                if order_side == "BUY":
                    current_exposure[0] = decimal_sum(
                        [current_exposure[0], delta_exposure]
                    )
                current_quantities[recommendation.symbol] = target

    unique_codes = tuple(dict.fromkeys(codes))
    return RiskEvaluation(
        recommendation.recommendation_id,
        recommendation.symbol,
        disposition,
        unique_codes,
        price,
        order_side if disposition is RiskDisposition.PREVIEW_APPROVED else None,
        order_quantity if disposition is RiskDisposition.PREVIEW_APPROVED else _ZERO,
        gross if disposition is RiskDisposition.PREVIEW_APPROVED else _ZERO,
        slippage if disposition is RiskDisposition.PREVIEW_APPROVED else _ZERO,
        commission if disposition is RiskDisposition.PREVIEW_APPROVED else _ZERO,
    )


def evaluate_shadow_recommendations(
    shadow_snapshot: ShadowPortfolioSnapshot,
    research: MarketResearchInput,
    batch: DecisionBatch,
    policy: RiskPolicy,
    *,
    decision_at: datetime,
) -> ShadowRiskPreview:
    """Evaluate recommendations against an adopted shadow snapshot without dispatch."""
    if not isinstance(shadow_snapshot, ShadowPortfolioSnapshot):
        raise ShadowPreviewError("SHADOW_SNAPSHOT_INVALID")
    if not isinstance(research, MarketResearchInput):
        raise ShadowPreviewError("RESEARCH_INVALID")
    if not isinstance(batch, DecisionBatch):
        raise ShadowPreviewError("DECISION_BATCH_INVALID")
    if not isinstance(policy, RiskPolicy):
        raise ShadowPreviewError("RISK_POLICY_INVALID")

    stamp = _require_utc(decision_at, "decision_at", "DECISION_AT_INVALID")

    observation = shadow_snapshot.observation
    _validate_shadow_observation_contract(
        observation,
        shadow_snapshot.account_binding,
        shadow_snapshot.attestation,
        allow_live_positions=shadow_snapshot.allow_live_positions,
    )
    if (
        shadow_snapshot.shadow_only is not True
        or shadow_snapshot.dispatch_authorized is not False
        or shadow_snapshot.attested_scope_caveats != SHADOW_ATTESTED_CAVEATS
    ):
        raise ShadowPreviewError("SHADOW_SNAPSHOT_INVALID")
    expected_snapshot_id = _shadow_snapshot_id(
        observation, shadow_snapshot.account_binding, shadow_snapshot.attestation
    )
    if shadow_snapshot.snapshot_id != expected_snapshot_id:
        raise ShadowPreviewError("SHADOW_SNAPSHOT_ID_MISMATCH")
    if stamp < observation.observed_at:
        raise ShadowPreviewError("OBSERVATION_FROM_FUTURE")
    if stamp - observation.observed_at > policy.maximum_observation_age:
        raise ShadowPreviewError("STALE_OBSERVATION")
    if (
        batch.portfolio_snapshot_id != observation.snapshot_id
        or batch.account_fingerprint != shadow_snapshot.account_binding.fingerprint
    ):
        raise ShadowPreviewError("BATCH_BINDING_MISMATCH")

    positions = {item.symbol: item for item in observation.positions}
    local_equity = observation.locally_computed_equity
    starting_cash = observation.cash
    unleveraged_buying_power = observation.unleveraged_buying_power
    available_cash = (
        min(starting_cash, observation.buying_power, unleveraged_buying_power)
        if starting_cash is not None
        and observation.buying_power is not None
        and unleveraged_buying_power is not None
        else None
    )
    if available_cash is None or local_equity is None:
        buy_budget = None
    else:
        reserve = decimal_multiply(local_equity, policy.minimum_cash_reserve_weight)
        buy_budget = max(_ZERO, decimal_sum([available_cash, decimal_negate(reserve)]))

    quantities = {symbol: position.quantity for symbol, position in positions.items()}
    exposure = decimal_sum(
        [
            item.market_value
            for item in observation.positions
            if item.market_value is not None and item.quantity > _ZERO
        ]
    )
    reserved_buy_cash = [_ZERO]
    current_exposure = [exposure]
    original = batch.recommendations

    def direction(item: Recommendation) -> int:
        current = quantities.get(item.symbol, _ZERO)
        target = item.target_quantity
        if item.action in {Action.SELL, Action.REDUCE}:
            return 0
        if item.action is Action.BUY:
            return 1
        if item.action is Action.REBALANCE and target is not None and target != current:
            return 0 if target < current else 1
        return 2

    evaluated: dict[UUID, RiskEvaluation] = {}
    sells = tuple(item for item in original if direction(item) == 0)
    buys = tuple(item for item in original if direction(item) == 1)
    no_orders = tuple(item for item in original if direction(item) == 2)

    for recommendation in sells:
        evaluated[recommendation.recommendation_id] = _evaluate_shadow_one(
            observation,
            research,
            batch,
            recommendation,
            policy,
            stamp,
            current_quantities=quantities,
            current_exposure=current_exposure,
            local_equity=local_equity,
            starting_cash=starting_cash,
            available_cash=available_cash,
            buy_budget=buy_budget,
            reserved_buy_cash=reserved_buy_cash,
            allow_live_positions=shadow_snapshot.allow_live_positions,
        )

    rebalance_active = any(item.action is Action.REBALANCE for item in original)
    blocked_rebalance_sell = rebalance_active and any(
        evaluated[item.recommendation_id].disposition is RiskDisposition.BLOCKED
        for item in sells
    )

    for recommendation in buys:
        if blocked_rebalance_sell:
            evaluated[recommendation.recommendation_id] = RiskEvaluation(
                recommendation_id=recommendation.recommendation_id,
                symbol=recommendation.symbol,
                disposition=RiskDisposition.BLOCKED,
                codes=(RiskCode.REBALANCE_DEPENDENCY_BLOCKED,),
                price=None,
                order_side=None,
                order_quantity=_ZERO,
                estimated_gross_notional=_ZERO,
                estimated_slippage=_ZERO,
                estimated_commission=_ZERO,
            )
            continue
        evaluated[recommendation.recommendation_id] = _evaluate_shadow_one(
            observation,
            research,
            batch,
            recommendation,
            policy,
            stamp,
            current_quantities=quantities,
            current_exposure=current_exposure,
            local_equity=local_equity,
            starting_cash=starting_cash,
            available_cash=available_cash,
            buy_budget=buy_budget,
            reserved_buy_cash=reserved_buy_cash,
            allow_live_positions=shadow_snapshot.allow_live_positions,
        )

    for recommendation in no_orders:
        evaluated[recommendation.recommendation_id] = _evaluate_shadow_one(
            observation,
            research,
            batch,
            recommendation,
            policy,
            stamp,
            current_quantities=quantities,
            current_exposure=current_exposure,
            local_equity=local_equity,
            starting_cash=starting_cash,
            available_cash=available_cash,
            buy_budget=buy_budget,
            reserved_buy_cash=reserved_buy_cash,
            allow_live_positions=shadow_snapshot.allow_live_positions,
        )

    evaluations = tuple(evaluated[item.recommendation_id] for item in original)
    order_plan = plan_preview(observation, batch, evaluations)
    if (
        order_plan.preview_only is not True
        or order_plan.dispatch_authorized is not False
    ):
        raise ShadowPreviewError("ORDER_PLAN_NOT_DISARMED")

    decision_batch_id = str(batch.decision_batch_id)
    preview_id = _shadow_preview_id(
        shadow_snapshot.snapshot_id, decision_batch_id, order_plan
    )
    return ShadowRiskPreview(
        preview_id=preview_id,
        shadow_snapshot=shadow_snapshot,
        decision_batch_id=decision_batch_id,
        evaluations=evaluations,
        order_plan=order_plan,
        attested_scope_caveats=shadow_snapshot.attested_scope_caveats,
        shadow_only=True,
        preview_only=True,
        dispatch_authorized=False,
    )


__all__ = [
    "SHADOW_ATTESTED_CAVEATS",
    "ShadowObservationAttestation",
    "ShadowObservationSource",
    "ShadowPortfolioSnapshot",
    "ShadowPreviewError",
    "ShadowRiskPreview",
    "adopt_shadow_observation",
    "build_shadow_observation_from_account_scope_payloads",
    "evaluate_shadow_recommendations",
    "load_shadow_observation_from_json",
    "q6_accepted_account_scope_attestation",
]
