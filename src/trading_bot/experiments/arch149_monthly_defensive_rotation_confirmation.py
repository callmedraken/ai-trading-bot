"""Source-only two-input Architecture-149 completed-years confirmation.

This module accepts immutable in-memory inputs only. It has no file, network,
provider, credential, broker, production, or holdout reader.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, date, time
from decimal import Decimal, localcontext
from enum import StrEnum
from hashlib import sha256
from typing import Final, cast
from zoneinfo import ZoneInfo

from trading_bot.domain import Bar, Symbol
from trading_bot.experiments.arch149_monthly_defensive_rotation import (
    DECIMAL_CONTEXT,
    STRATEGY_ID,
    DailyEquityMark,
    MonthlyTarget,
    RotationFill,
    RotationReplay,
    TargetResolution,
    _month_end_indices,
    _replay_monthly_defensive_rotation_series,
    _session_date,
    _signals,
    _validated_bars,
    monthly_rotation_identity,
)
from trading_bot.experiments.arch149_monthly_defensive_rotation_evidence import (
    _STRESS_MAX_DRAWDOWN_LIMIT,
    ZERO_EFFECT_COUNTER_NAMES,
    PartitionDiagnostics,
    _date_in_window,
    _is_sha_identity,
    _json_value,
    _partition_statistics_fields,
    _same_signal_decisions,
    _validate_dataset_binding,
    _validate_fills,
    _validate_source_ids,
)
from trading_bot.experiments.filtered_trend_campaign import (
    BASE_COSTS,
    STARTING_CASH,
    STRESS_COSTS,
    Costs,
)
from trading_bot.experiments.filtered_trend_data import (
    ADJUSTMENT,
    ADJUSTMENT_SEMANTICS,
    ASOF,
    CURRENCY,
    FEED,
    MAX_DATASET_BYTES,
    PRICE_BASIS,
    PROVIDER_ENDPOINT,
    PROVIDER_NAME,
    SORT,
    TIMEFRAME,
    UNIVERSE,
    MultiAssetDataset,
    _canonical_decimal,
)
from trading_bot.experiments.historical_research_sessions import (
    published_historical_session_authority,
)

CONFIRMATION_SCHEMA: Final = "arch149-monthly-defensive-rotation-confirmation/v1"
CONFIRMATION_EVIDENCE_SCHEMA: Final = (
    "arch149-monthly-defensive-rotation-confirmation-evidence/v1"
)
CONFIRMATION_DATA_IDENTITY_VERSION: Final = (
    "arch149-monthly-defensive-rotation-confirmation-data-identity/v1"
)
CONFIRMATION_TARGET_START: Final = date(2023, 12, 1)
CONFIRMATION_START: Final = date(2024, 1, 1)
CONFIRMATION_END: Final = date(2026, 1, 1)
CONFIRMATION_YEARS: Final = (2024, 2025)
CONFIRMATION_PARTITION_LABELS: Final = (
    "CONFIRMATION_FULL",
    "2024",
    "2025",
)
PASSIVE_COMPARISON_BASIS: Final = (
    "ADJUSTED_PRICE_FIRST_SCORING_OPEN_TO_LAST_SCORING_CLOSE"
)
_NEW_YORK: Final = ZoneInfo("America/New_York")
_PROVIDER_SEMANTICS: Final = (
    ("provider", PROVIDER_NAME),
    ("endpoint", PROVIDER_ENDPOINT),
    ("timeframe", TIMEFRAME),
    ("feed", FEED),
    ("currency", CURRENCY),
    ("asof", ASOF),
    ("sort", SORT),
    ("adjustment", ADJUSTMENT),
    ("adjustment_semantics", ADJUSTMENT_SEMANTICS),
    ("request_start", "2024-01-01T00:00:00Z"),
    ("request_end_exclusive", "2026-01-01T00:00:00Z"),
)
_REPORTING_CONVENTIONS: Final = (
    "A147_2016_2023_WARMUP_IS_SIGNAL_LOOKBACK_ONLY",
    "DECEMBER_2023_TARGET_EXECUTES_AT_FIRST_QUALIFIED_2024_OPEN",
    "DECEMBER_2025_TARGET_IS_TERMINAL_WITHOUT_2026_OPEN_LOOKUP",
    "ANNUAL_PARTITIONS_SLICE_ONE_CONTINUOUS_PORTFOLIO_PATH",
    "FRESH_100000_CASH_FOR_EACH_BASE_AND_STRESS_REPLAY",
    "CLASSIFICATION_USES_STRESS_ONLY_AND_IS_CANDIDATE_ONLY",
    "SPY_QQQ_ARE_DESCRIPTIVE_ADJUSTED_PRICE_COMPARISONS_ONLY",
)


class ConfirmationError(ValueError):
    """Invalid, unbound, or incomplete Architecture-149 confirmation input."""


class ConfirmationClassification(StrEnum):
    CONFIRMATION_REJECTED = "CONFIRMATION_REJECTED"
    CONFIRMATION_CANDIDATE_ONLY = "CONFIRMATION_CANDIDATE_ONLY"


@dataclass(frozen=True, slots=True)
class ConfirmationRotationReplay(RotationReplay):
    """Current V2 replay record with confirmation-only date bounds."""

    def __post_init__(self) -> None:
        if self.strategy_id != STRATEGY_ID or not self.dataset_identity:
            raise ConfirmationError(
                "replay is not bound to the frozen candidate and input pair"
            )
        if type(self.costs) is not Costs or self.costs not in (
            BASE_COSTS,
            STRESS_COSTS,
        ):
            raise ConfirmationError("only exact BASE and STRESS costs are supported")
        if self.initial_equity != STARTING_CASH:
            raise ConfirmationError("each cost replay must start with $100,000 CASH")
        if not self.targets or not self.daily_marks:
            raise ConfirmationError("confirmation replay evidence cannot be empty")
        if (
            any(type(target) is not MonthlyTarget for target in self.targets)
            or any(type(fill) is not RotationFill for fill in self.fills)
            or any(type(mark) is not DailyEquityMark for mark in self.daily_marks)
        ):
            raise TypeError("replay collections must contain exact immutable records")
        if tuple(fill.turnover_notional for fill in self.fills) != self.fill_turnovers:
            raise ConfirmationError("fill turnover values must match trade audit")
        target_dates = tuple(target.signal_date for target in self.targets)
        if tuple(sorted(set(target_dates))) != target_dates:
            raise ConfirmationError(
                "targets must be unique and chronologically ordered"
            )
        mark_dates = tuple(mark.session_date for mark in self.daily_marks)
        if tuple(sorted(set(mark_dates))) != mark_dates or any(
            not CONFIRMATION_START <= day < CONFIRMATION_END for day in mark_dates
        ):
            raise ConfirmationError(
                "daily marks must be ordered and bounded to 2024-2025"
            )
        if any(
            not CONFIRMATION_START
            <= fill.timestamp.astimezone(_NEW_YORK).date()
            < CONFIRMATION_END
            for fill in self.fills
        ):
            raise ConfirmationError("fills must remain inside 2024-2025")
        if (
            tuple(symbol for symbol, _ in self.months_held) != UNIVERSE
            or tuple(symbol for symbol, _ in self.entry_counts) != UNIVERSE
        ):
            raise ConfirmationError(
                "per-symbol metrics must preserve the frozen universe order"
            )
        if not _verify_confirmation_replay_identity(self):
            raise ConfirmationError("confirmation replay identity is invalid")


def _verify_confirmation_replay_identity(
    replay: ConfirmationRotationReplay,
) -> bool:
    """Recompute V2 replay component identities without changing A149 bounds."""
    if type(replay) is not ConfirmationRotationReplay:
        return False
    if any(
        target.identity
        != monthly_rotation_identity("monthly-target", target.identity_material)
        for target in replay.targets
    ):
        return False
    if any(
        fill.identity != monthly_rotation_identity("trade-fill", fill.identity_material)
        for fill in replay.fills
    ):
        return False
    target_identity = monthly_rotation_identity(
        "target-sequence", tuple(target.identity for target in replay.targets)
    )
    trade_identity = monthly_rotation_identity(
        "trade-audit", tuple(fill.identity for fill in replay.fills)
    )
    equity_identity = monthly_rotation_identity(
        "daily-equity-series",
        (
            replay.initial_equity,
            tuple(mark.identity_material for mark in replay.daily_marks),
        ),
    )
    return (
        replay.target_sequence_identity == target_identity
        and replay.trade_audit_identity == trade_identity
        and replay.daily_equity_identity == equity_identity
        and replay.identity
        == monthly_rotation_identity("portfolio-replay", replay.identity_material)
    )


@dataclass(frozen=True, slots=True)
class ConfirmationPartitionDiagnostics(PartitionDiagnostics):
    """Current V2 diagnostics with frozen 2024-2025 report windows."""

    def __post_init__(self) -> None:
        expected_windows = {
            "CONFIRMATION_FULL": (CONFIRMATION_START, CONFIRMATION_END),
            "2024": (date(2024, 1, 1), date(2025, 1, 1)),
            "2025": (date(2025, 1, 1), CONFIRMATION_END),
        }
        if expected_windows.get(self.label) != (self.start, self.end_exclusive):
            raise ConfirmationError(
                "confirmation label and window must match the frozen V2 map"
            )
        decimal_values = (
            self.opening_equity,
            self.final_equity,
            self.net_return,
            self.cagr,
            self.maximum_drawdown,
            self.turnover_notional,
            self.turnover,
            self.time_invested,
        )
        if any(
            type(value) is not Decimal or not value.is_finite()
            for value in decimal_values
        ):
            raise ConfirmationError("partition metrics must be finite Decimals")
        if self.annualized_volatility is not None and (
            type(self.annualized_volatility) is not Decimal
            or not self.annualized_volatility.is_finite()
            or self.annualized_volatility < 0
        ):
            raise ConfirmationError(
                "annualized volatility must be nonnegative or undefined"
            )
        if self.sharpe_ratio is not None and (
            type(self.sharpe_ratio) is not Decimal or not self.sharpe_ratio.is_finite()
        ):
            raise ConfirmationError("Sharpe ratio must be finite or undefined")
        if self.opening_equity <= 0 or self.final_equity <= 0:
            raise ConfirmationError("portfolio equity must remain positive")
        if not Decimal(0) <= self.maximum_drawdown <= Decimal(1):
            raise ConfirmationError("maximum drawdown must be a nonnegative fraction")
        if not Decimal(0) <= self.time_invested <= Decimal(1):
            raise ConfirmationError("time invested must be a session fraction")
        counts = (
            self.month_end_signal_count,
            self.missing_input_no_rebalance_count,
            self.executable_rebalance_count,
            self.unchanged_target_count,
            self.cash_target_count,
            self.etf_switch_count,
            self.insufficient_whole_shares_count,
            self.fill_count,
        )
        if any(type(count) is not int or count < 0 for count in counts):
            raise ConfirmationError("partition event counts must be nonnegative")
        for vector in (self.months_held, self.entry_count_by_symbol):
            if (
                type(vector) is not tuple
                or tuple(symbol for symbol, _ in vector) != UNIVERSE
                or any(type(count) is not int or count < 0 for _, count in vector)
            ):
                raise ConfirmationError(
                    "per-symbol metrics must preserve universe order"
                )
        if type(self.annual_returns) is not tuple or any(
            type(item) is not tuple
            or len(item) != 2
            or type(item[0]) is not str
            or type(item[1]) is not Decimal
            or not item[1].is_finite()
            for item in self.annual_returns
        ):
            raise ConfirmationError(
                "annual returns must be an ordered immutable Decimal vector"
            )
        if any(
            not _is_sha_identity(value)
            for value in (
                self.target_sequence_identity,
                self.trade_audit_identity,
                self.daily_equity_identity,
            )
        ):
            raise ConfirmationError("partition component identities must be UUID5")
        object.__setattr__(
            self,
            "identity",
            monthly_rotation_identity("confirmation-partition", self.identity_material),
        )


@dataclass(frozen=True, slots=True)
class ConfirmationSymbolDataset:
    symbol: str
    bars: tuple[Bar, ...]


@dataclass(frozen=True, slots=True)
class ConfirmationInputBinding:
    role: str
    dataset_identity: str
    sha256: str
    byte_length: int
    price_basis: str
    start: date
    end_exclusive: date

    def __post_init__(self) -> None:
        expected = {
            "A147_PRE_2024_WARMUP": (date(2016, 1, 1), date(2024, 1, 1)),
            "CONFIRMATION_2024_2025": (CONFIRMATION_START, CONFIRMATION_END),
        }
        if (
            self.role not in expected
            or (self.start, self.end_exclusive) != expected[self.role]
        ):
            raise ConfirmationError("input binding role or date bounds are invalid")
        if self.price_basis != PRICE_BASIS:
            raise ConfirmationError("input binding price basis is not frozen")
        if type(self.dataset_identity) is not str or not re.fullmatch(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
            self.dataset_identity,
        ):
            raise ConfirmationError("input dataset identity must be a lower-case UUID")
        if type(self.sha256) is not str or not re.fullmatch(
            r"[0-9a-f]{64}", self.sha256
        ):
            raise ConfirmationError("input canonical SHA-256 is invalid")
        if type(self.byte_length) is not int or self.byte_length <= 0:
            raise ConfirmationError("input canonical byte length must be positive")

    @property
    def identity_material(self) -> tuple[object, ...]:
        return (
            self.role,
            self.dataset_identity,
            self.sha256,
            self.byte_length,
            self.price_basis,
            self.start,
            self.end_exclusive,
        )


@dataclass(frozen=True, slots=True)
class ConfirmationDataset:
    """Immutable 2024-2025 daily input; construction performs no acquisition."""

    datasets: tuple[ConfirmationSymbolDataset, ...]
    identity: str
    sha256: str
    schema: str = field(default=CONFIRMATION_SCHEMA, init=False)
    price_basis: str = field(default=PRICE_BASIS, init=False)
    provider_semantics: tuple[tuple[str, str], ...] = field(
        default=_PROVIDER_SEMANTICS, init=False
    )

    def __post_init__(self) -> None:
        if (
            type(self.datasets) is not tuple
            or tuple(
                item.symbol if type(item) is ConfirmationSymbolDataset else None
                for item in self.datasets
            )
            != UNIVERSE
        ):
            raise ConfirmationError(
                "confirmation input must contain the ordered eight-symbol universe"
            )
        expected_sessions = _expected_confirmation_sessions()
        expected_set = set(expected_sessions)
        reference: tuple[date, ...] | None = None
        for item in self.datasets:
            if (
                type(item.bars) is not tuple
                or tuple(_session_date(bar) for bar in item.bars if type(bar) is Bar)
                != expected_sessions
            ):
                raise ConfirmationError(
                    "each symbol must cover every qualified 2024-2025 session"
                )
            dates: list[date] = []
            for bar in item.bars:
                if type(bar) is not Bar or bar.symbol != Symbol(item.symbol):
                    raise ConfirmationError("confirmation bars must match their symbol")
                local = bar.timestamp.astimezone(_NEW_YORK)
                if local.timetz().replace(tzinfo=None) != time.min:
                    raise ConfirmationError(
                        "daily confirmation bars must use New York midnight"
                    )
                if local.date() not in expected_set:
                    raise ConfirmationError(
                        "confirmation input contains a date outside 2024-2025"
                    )
                for price in (bar.open, bar.high, bar.low, bar.close):
                    _canonical_decimal(price)
                if type(bar.volume) is not int or bar.volume < 0:
                    raise ConfirmationError(
                        "confirmation volume must be a nonnegative integer"
                    )
                dates.append(local.date())
            frozen_dates = tuple(dates)
            if reference is None:
                reference = frozen_dates
            elif reference != frozen_dates:
                raise ConfirmationError(
                    "all symbols must share identical qualified sessions"
                )
        expected_identity = _confirmation_dataset_identity(self.datasets)
        if self.identity != expected_identity:
            raise ConfirmationError(
                "confirmation dataset identity does not match semantic bars"
            )
        if type(self.sha256) is not str or not re.fullmatch(
            r"[0-9a-f]{64}", self.sha256
        ):
            raise ConfirmationError("confirmation dataset SHA-256 is invalid")
        body = _confirmation_dataset_bytes(self.identity, self.datasets)
        if len(body) > MAX_DATASET_BYTES:
            raise ConfirmationError(
                "confirmation canonical dataset exceeds the supported size"
            )
        digest = sha256(body).hexdigest()
        if digest != self.sha256:
            raise ConfirmationError(
                "confirmation dataset SHA-256 does not match canonical bytes"
            )

    def to_json(self) -> str:
        return _confirmation_dataset_bytes(self.identity, self.datasets).decode("utf-8")

    def evidence_binding(self) -> ConfirmationInputBinding:
        if self.identity != _confirmation_dataset_identity(self.datasets):
            raise ConfirmationError(
                "confirmation input identity changed after construction"
            )
        body = _confirmation_dataset_bytes(self.identity, self.datasets)
        if sha256(body).hexdigest() != self.sha256:
            raise ConfirmationError(
                "confirmation input hash changed after construction"
            )
        return ConfirmationInputBinding(
            "CONFIRMATION_2024_2025",
            self.identity,
            sha256(body).hexdigest(),
            len(body),
            self.price_basis,
            CONFIRMATION_START,
            CONFIRMATION_END,
        )


@dataclass(frozen=True, slots=True)
class ConfirmationPassiveComparison:
    symbol: str
    basis: str
    start_session: date
    end_session: date
    starting_open: Decimal
    ending_close: Decimal
    price_return: Decimal

    def __post_init__(self) -> None:
        if (
            self.symbol not in ("SPY", "QQQ")
            or self.basis != PASSIVE_COMPARISON_BASIS
            or not CONFIRMATION_START
            <= self.start_session
            < self.end_session
            < CONFIRMATION_END
        ):
            raise ConfirmationError(
                "passive comparison is outside the frozen V2 basis or dates"
            )
        if any(
            type(value) is not Decimal or not value.is_finite() or value <= 0
            for value in (self.starting_open, self.ending_close)
        ):
            raise ConfirmationError(
                "passive comparison prices must be positive Decimals"
            )
        with localcontext(DECIMAL_CONTEXT):
            if self.price_return != (
                self.ending_close / self.starting_open - Decimal(1)
            ):
                raise ConfirmationError(
                    "passive comparison return differs from its adjusted endpoints"
                )

    @property
    def identity_material(self) -> tuple[object, ...]:
        return (
            self.symbol,
            self.basis,
            self.start_session,
            self.end_session,
            self.starting_open,
            self.ending_close,
            self.price_return,
        )


@dataclass(frozen=True, slots=True)
class ConfirmationCostCaseEvidence:
    costs: Costs
    replay: ConfirmationRotationReplay
    partitions: tuple[ConfirmationPartitionDiagnostics, ...]
    identity: str = field(init=False)

    def __post_init__(self) -> None:
        if (
            type(self.costs) is not Costs
            or self.costs not in (BASE_COSTS, STRESS_COSTS)
            or type(self.replay) is not ConfirmationRotationReplay
            or self.replay.costs != self.costs
            or type(self.partitions) is not tuple
            or any(
                type(item) is not ConfirmationPartitionDiagnostics
                for item in self.partitions
            )
            or tuple(item.label for item in self.partitions)
            != CONFIRMATION_PARTITION_LABELS
        ):
            raise ConfirmationError(
                "confirmation reports require full, 2024 and 2025 partitions"
            )
        full = self.partitions[0]
        annual = tuple(
            (str(year), self.partitions[index].net_return)
            for index, year in enumerate(CONFIRMATION_YEARS, start=1)
        )
        if (
            full.opening_equity != self.replay.initial_equity
            or full.final_equity != self.replay.final_equity
            or full.annual_returns != annual
            or full.target_sequence_identity != self.replay.target_sequence_identity
            or full.trade_audit_identity != self.replay.trade_audit_identity
            or full.daily_equity_identity != self.replay.daily_equity_identity
        ):
            raise ConfirmationError(
                "confirmation full partition differs from the continuous replay"
            )
        object.__setattr__(
            self,
            "identity",
            monthly_rotation_identity(
                "confirmation-cost-case",
                (
                    (self.replay.costs.commission, self.replay.costs.slippage_bps),
                    self.replay.identity,
                    tuple(item.identity for item in self.partitions),
                ),
            ),
        )


@dataclass(frozen=True, slots=True)
class ConfirmationEvidenceReport:
    source_head: str
    source_tree: str
    replay_dataset_identity: str
    input_bindings: tuple[ConfirmationInputBinding, ConfirmationInputBinding]
    base: ConfirmationCostCaseEvidence
    stress: ConfirmationCostCaseEvidence
    passive_comparisons: tuple[ConfirmationPassiveComparison, ...]
    classification: ConfirmationClassification
    zero_effects: tuple[tuple[str, int], ...]
    identity: str = field(init=False)
    schema: str = field(default=CONFIRMATION_EVIDENCE_SCHEMA, init=False)
    strategy_id: str = field(default=STRATEGY_ID, init=False)
    final_holdout_sealed: bool = field(default=True, init=False)
    reporting_conventions: tuple[str, ...] = field(
        default=_REPORTING_CONVENTIONS, init=False
    )

    def __post_init__(self) -> None:
        _validate_source_ids(self.source_head, self.source_tree)
        if tuple(
            item.role if type(item) is ConfirmationInputBinding else None
            for item in self.input_bindings
        ) != (
            "A147_PRE_2024_WARMUP",
            "CONFIRMATION_2024_2025",
        ):
            raise ConfirmationError(
                "report must bind warmup and confirmation separately"
            )
        expected_pair_identity = _confirmation_input_pair_identity(self.input_bindings)
        if (
            expected_pair_identity != self.replay_dataset_identity
            or self.base.costs != BASE_COSTS
            or self.stress.costs != STRESS_COSTS
            or self.base.replay.dataset_identity != self.replay_dataset_identity
            or self.stress.replay.dataset_identity != self.replay_dataset_identity
            or self.base.replay.costs != self.base.costs
            or self.stress.replay.costs != self.stress.costs
            or not _same_signal_decisions(
                self.base.replay.targets, self.stress.replay.targets
            )
        ):
            raise ConfirmationError(
                "BASE/STRESS replays do not share the bound confirmation inputs"
            )
        if tuple(item.symbol for item in self.passive_comparisons) != ("SPY", "QQQ"):
            raise ConfirmationError(
                "confirmation requires ordered descriptive SPY and QQQ comparisons"
            )
        if self.classification is not _classify_confirmation_stress(
            self.stress.partitions[0]
        ):
            raise ConfirmationError(
                "classification differs from frozen V2 STRESS boundaries"
            )
        if self.zero_effects != tuple((name, 0) for name in ZERO_EFFECT_COUNTER_NAMES):
            raise ConfirmationError(
                "confirmation evaluation must retain zero external effects"
            )
        object.__setattr__(
            self,
            "identity",
            monthly_rotation_identity("confirmation-report", self.identity_material),
        )

    @property
    def identity_material(self) -> tuple[object, ...]:
        return (
            self.schema,
            self.strategy_id,
            self.source_head,
            self.source_tree,
            self.replay_dataset_identity,
            tuple(item.identity_material for item in self.input_bindings),
            self.base.identity,
            self.stress.identity,
            tuple(item.identity_material for item in self.passive_comparisons),
            self.classification.value,
            self.zero_effects,
            self.final_holdout_sealed,
            self.reporting_conventions,
        )

    def to_dict(self) -> dict[str, object]:
        return _json_value(self)

    def to_json(self) -> str:
        return json.dumps(
            self.to_dict(),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )


def evaluate_monthly_defensive_rotation_confirmation(
    warmup_dataset: MultiAssetDataset,
    confirmation_dataset: ConfirmationDataset,
    *,
    source_head: str,
    source_tree: str,
) -> ConfirmationEvidenceReport:
    """Build one synthetic-testable, no-effect V2 report from two in-memory inputs."""
    with localcontext(DECIMAL_CONTEXT):
        return _evaluate_monthly_defensive_rotation_confirmation(
            warmup_dataset,
            confirmation_dataset,
            source_head=source_head,
            source_tree=source_tree,
        )


def _evaluate_monthly_defensive_rotation_confirmation(
    warmup_dataset: MultiAssetDataset,
    confirmation_dataset: ConfirmationDataset,
    *,
    source_head: str,
    source_tree: str,
) -> ConfirmationEvidenceReport:
    _validate_source_ids(source_head, source_tree)
    if type(confirmation_dataset) is not ConfirmationDataset:
        raise ConfirmationError(
            "an exact immutable 2024-2025 confirmation input is required"
        )
    warmup_binding = _validate_dataset_binding(warmup_dataset)
    warmup_series = _validated_bars(warmup_dataset)
    confirmation_binding = confirmation_dataset.evidence_binding()
    warmup_dates = tuple(_session_date(bar) for bar in warmup_series[0])
    confirmation_series = tuple(item.bars for item in confirmation_dataset.datasets)
    confirmation_dates = tuple(_session_date(bar) for bar in confirmation_series[0])
    if not warmup_dates or warmup_dates[-1] >= confirmation_dates[0]:
        raise ConfirmationError("warmup and confirmation inputs must not overlap")
    combined_series = tuple(
        tuple(warmup_series[index]) + tuple(confirmation_series[index])
        for index in range(len(UNIVERSE))
    )
    combined_dates = warmup_dates + confirmation_dates
    input_bindings = (
        ConfirmationInputBinding(
            "A147_PRE_2024_WARMUP",
            warmup_binding.dataset_identity,
            warmup_binding.sha256,
            warmup_binding.byte_length,
            warmup_binding.price_basis,
            warmup_binding.start.date(),
            warmup_binding.end_exclusive.date(),
        ),
        confirmation_binding,
    )
    pair_identity = _confirmation_input_pair_identity(input_bindings)
    base_replay = _build_confirmation_replay(
        pair_identity, combined_series, combined_dates, BASE_COSTS
    )
    stress_replay = _build_confirmation_replay(
        pair_identity, combined_series, combined_dates, STRESS_COSTS
    )
    _validate_confirmation_replay(base_replay, combined_series, combined_dates)
    _validate_confirmation_replay(stress_replay, combined_series, combined_dates)
    if not _same_signal_decisions(base_replay.targets, stress_replay.targets):
        raise ConfirmationError(
            "BASE and STRESS must preserve exact monthly signal decisions"
        )
    base = _build_confirmation_case(base_replay)
    stress = _build_confirmation_case(stress_replay)
    return ConfirmationEvidenceReport(
        source_head,
        source_tree,
        pair_identity,
        input_bindings,
        base,
        stress,
        _passive_comparisons(confirmation_dataset),
        _classify_confirmation_stress(stress.partitions[0]),
        tuple((name, 0) for name in ZERO_EFFECT_COUNTER_NAMES),
    )


def _build_confirmation_replay(
    pair_identity: str,
    series: tuple[tuple[Bar, ...], ...],
    dates: tuple[date, ...],
    costs: Costs,
) -> ConfirmationRotationReplay:
    if type(costs) is not Costs or costs not in (BASE_COSTS, STRESS_COSTS):
        raise ConfirmationError("only frozen BASE and STRESS costs are supported")
    with localcontext(DECIMAL_CONTEXT):
        signals = _signals(
            series,
            signal_start=CONFIRMATION_TARGET_START,
            action_end=CONFIRMATION_END,
        )
        return cast(
            ConfirmationRotationReplay,
            _replay_monthly_defensive_rotation_series(
                dataset_identity=pair_identity,
                series=series,
                dates=dates,
                costs=costs,
                signals=signals,
                reporting_start=CONFIRMATION_START,
                reporting_end=CONFIRMATION_END,
                terminal_resolution=TargetResolution.END_OF_CONFIRMATION,
                replay_type=ConfirmationRotationReplay,
            ),
        )


def _validate_confirmation_replay(
    replay: ConfirmationRotationReplay,
    series: tuple[tuple[Bar, ...], ...],
    dates: tuple[date, ...],
) -> None:
    if not _verify_confirmation_replay_identity(replay):
        raise ConfirmationError("confirmation replay identity is invalid")
    expected_marks = _expected_confirmation_sessions()
    if tuple(mark.session_date for mark in replay.daily_marks) != expected_marks:
        raise ConfirmationError(
            "confirmation marks must exactly cover completed 2024-2025 sessions"
        )
    expected_targets = tuple(
        dates[index]
        for index in _month_end_indices(dates, CONFIRMATION_TARGET_START)
        if dates[index] < CONFIRMATION_END
    )
    if tuple(target.signal_date for target in replay.targets) != expected_targets:
        raise ConfirmationError(
            "confirmation target chronology is incomplete or out of bounds"
        )
    if not replay.targets or replay.targets[0].signal_date.year != 2023:
        raise ConfirmationError("the December 2023 warmup target must be retained")
    first_action = min(expected_marks)
    if replay.targets[0].next_session != first_action:
        raise ConfirmationError(
            "December 2023 target must execute at the first qualified 2024 OPEN"
        )
    date_index = {day: index for index, day in enumerate(dates)}
    for target in replay.targets:
        position = date_index[target.signal_date]
        expected_next = dates[position + 1] if position + 1 < len(dates) else None
        if target.signal_date == expected_targets[-1]:
            expected_next = None
        if target.next_session != expected_next:
            raise ConfirmationError(
                "target action date must be the next supplied qualified session"
            )
    terminal = replay.targets[-1]
    if (
        terminal.signal_date.year != 2025
        or terminal.signal_date.month != 12
        or terminal.resolution is not TargetResolution.END_OF_CONFIRMATION
        or terminal.next_session is not None
    ):
        raise ConfirmationError(
            "December 2025 target must be non-executable without a 2026 lookup"
        )
    if any(
        mark.session_date < CONFIRMATION_START or mark.session_date >= CONFIRMATION_END
        for mark in replay.daily_marks
    ) or any(
        target.signal_date >= CONFIRMATION_END
        or (target.next_session is not None and target.next_session >= CONFIRMATION_END)
        for target in replay.targets
    ):
        raise ConfirmationError("a 2026 date entered the confirmation replay")
    bars = {
        (symbol, _session_date(bar)): bar
        for symbol, symbol_bars in zip(UNIVERSE, series, strict=True)
        for bar in symbol_bars
    }
    _validate_fills(replay, bars, replay.costs)


def _build_confirmation_partition(
    replay: ConfirmationRotationReplay,
    label: str,
    start: date,
    end_exclusive: date,
    calendar_years: int,
    *,
    annual_returns: tuple[tuple[str, Decimal], ...] | None = None,
) -> ConfirmationPartitionDiagnostics:
    if not any(
        _date_in_window(mark.session_date, start, end_exclusive)
        for mark in replay.daily_marks
    ):
        raise ConfirmationError(
            "every frozen confirmation partition needs scoring marks"
        )
    return ConfirmationPartitionDiagnostics(
        **_partition_statistics_fields(
            replay,
            label,
            start,
            end_exclusive,
            calendar_years,
            annual_returns=annual_returns,
            full_partition_label="CONFIRMATION_FULL",
            identity_namespace="confirmation-partition",
        )
    )


def _build_confirmation_case(
    replay: ConfirmationRotationReplay,
) -> ConfirmationCostCaseEvidence:
    annual = tuple(
        _build_confirmation_partition(
            replay,
            str(year),
            date(year, 1, 1),
            date(year + 1, 1, 1),
            1,
        )
        for year in CONFIRMATION_YEARS
    )
    full = _build_confirmation_partition(
        replay,
        "CONFIRMATION_FULL",
        CONFIRMATION_START,
        CONFIRMATION_END,
        2,
        annual_returns=tuple(
            (str(year), part.net_return)
            for year, part in zip(CONFIRMATION_YEARS, annual, strict=True)
        ),
    )
    return ConfirmationCostCaseEvidence(replay.costs, replay, (full, *annual))


def _classify_confirmation_stress(
    full: ConfirmationPartitionDiagnostics,
) -> ConfirmationClassification:
    annual_returns = tuple(value for _, value in full.annual_returns)
    if len(annual_returns) != 2:
        raise ConfirmationError(
            "V2 STRESS classification requires 2024 and 2025 returns"
        )
    with localcontext(DECIMAL_CONTEXT):
        median_annual_return = sum(annual_returns, Decimal(0)) / Decimal(2)
        if (
            full.net_return <= 0
            or median_annual_return <= 0
            or sum(value > 0 for value in annual_returns) < 2
            or full.maximum_drawdown > _STRESS_MAX_DRAWDOWN_LIMIT
        ):
            return ConfirmationClassification.CONFIRMATION_REJECTED
    return ConfirmationClassification.CONFIRMATION_CANDIDATE_ONLY


def _passive_comparisons(
    dataset: ConfirmationDataset,
) -> tuple[ConfirmationPassiveComparison, ...]:
    comparisons: list[ConfirmationPassiveComparison] = []
    for symbol in ("SPY", "QQQ"):
        bars = next(item.bars for item in dataset.datasets if item.symbol == symbol)
        start = bars[0]
        end = bars[-1]
        comparisons.append(
            ConfirmationPassiveComparison(
                symbol,
                PASSIVE_COMPARISON_BASIS,
                _session_date(start),
                _session_date(end),
                start.open,
                end.close,
                end.close / start.open - Decimal(1),
            )
        )
    return tuple(comparisons)


def _expected_confirmation_sessions() -> tuple[date, ...]:
    sessions = tuple(
        session
        for session in published_historical_session_authority().sessions
        if CONFIRMATION_START <= session < CONFIRMATION_END
    )
    if not sessions or sessions[0].year != 2024 or sessions[-1].year != 2025:
        raise ConfirmationError(
            "published XNYS session authority lacks completed 2024-2025 coverage"
        )
    return sessions


def _confirmation_dataset_identity(
    datasets: tuple[ConfirmationSymbolDataset, ...],
) -> str:
    material = tuple(
        (
            item.symbol,
            tuple(
                (
                    bar.symbol.value,
                    bar.timestamp.astimezone(UTC)
                    .isoformat(timespec="microseconds")
                    .replace("+00:00", "Z"),
                    _canonical_decimal(bar.open),
                    _canonical_decimal(bar.high),
                    _canonical_decimal(bar.low),
                    _canonical_decimal(bar.close),
                    bar.volume,
                )
                for bar in item.bars
            ),
        )
        for item in datasets
    )
    return monthly_rotation_identity(
        "confirmation-dataset",
        (
            CONFIRMATION_DATA_IDENTITY_VERSION,
            PRICE_BASIS,
            _PROVIDER_SEMANTICS,
            material,
        ),
    )


def _confirmation_input_pair_identity(
    bindings: tuple[ConfirmationInputBinding, ConfirmationInputBinding],
) -> str:
    if (
        type(bindings) is not tuple
        or len(bindings) != 2
        or any(type(item) is not ConfirmationInputBinding for item in bindings)
    ):
        raise ConfirmationError("confirmation requires the exact two input bindings")
    return monthly_rotation_identity(
        "confirmation-input-pair",
        tuple(item.identity_material for item in bindings),
    )


def _confirmation_dataset_bytes(
    identity: str, datasets: tuple[ConfirmationSymbolDataset, ...]
) -> bytes:
    rows = []
    for item in datasets:
        rows.append(
            {
                "symbol": item.symbol,
                "bars": [
                    {
                        "symbol": bar.symbol.value,
                        "timestamp": bar.timestamp.astimezone(UTC)
                        .isoformat(timespec="microseconds")
                        .replace("+00:00", "Z"),
                        "open": _canonical_decimal(bar.open),
                        "high": _canonical_decimal(bar.high),
                        "low": _canonical_decimal(bar.low),
                        "close": _canonical_decimal(bar.close),
                        "volume": bar.volume,
                    }
                    for bar in item.bars
                ],
            }
        )
    document = {
        "schema": CONFIRMATION_SCHEMA,
        "identity": identity,
        "price_basis": PRICE_BASIS,
        "provider_semantics": dict(_PROVIDER_SEMANTICS),
        "datasets": rows,
    }
    return json.dumps(
        document,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")
