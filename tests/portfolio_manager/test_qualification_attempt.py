from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Lock
from types import SimpleNamespace

import pytest

from trading_bot.portfolio_manager import qualification_attempt as attempt
from trading_bot.robinhood_mcp.current_read_schema_qualification import (
    ArgumentSchemaFact,
    CurrentReadSchemaQualification,
    OrderScopeQualification,
    ReadToolSchemaFact,
    SchemaFieldStatus,
    SchemaQualificationStatus,
)
from trading_bot.robinhood_mcp.current_read_transport import READ_TOOLS

_ACCOUNT = "SYNTHETIC-ACCOUNT-DO-NOT-PUBLISH"
_ACCOUNT_FINGERPRINT = hashlib.sha256(_ACCOUNT.encode("utf-8")).hexdigest()
_ATTEMPT_ID = "0123456789abcdef0123456789abcdef"


def _source() -> attempt._SourceIdentity:
    return attempt._SourceIdentity(
        repository="F:\\AI\\worktrees\\ai-trading-bot-portfolio-manager-current",
        branch="feature/robinhood-portfolio-manager-current",
        head="a" * 40,
        tree="b" * 40,
        origin="https://github.com/callmedraken/ai-trading-bot.git",
        remote_feature_head="a" * 40,
        remote_develop_head="c" * 40,
        feature_authority="PASS",
        prospective_develop_authority="PASS",
    )


def test_metadata_source_capture_uses_retained_union_without_changing_read_path(
    monkeypatch,
) -> None:
    from scripts import checkpoint_runner as runner
    from scripts import current_source_authority

    root = Path(attempt.__file__).resolve().parents[3]
    head = "a" * 40
    tree = "b" * 40
    develop = "c" * 40
    branch = attempt._EXPECTED_BRANCH
    feature_ref = attempt._FEATURE_REF
    develop_ref = attempt._DEVELOP_REF
    remote = f"{head}\t{feature_ref}\n{develop}\t{develop_ref}\n"
    profile = replace(attempt._PM2A_METADATA_PROFILE, expected_worktree=root)
    ls_remote_calls: list[int] = []

    def git_text(_root, *args):
        if args == ("rev-parse", "--show-toplevel"):
            return str(root)
        if args == ("branch", "--show-current"):
            return branch
        if args == ("rev-parse", "--verify", "HEAD"):
            return head
        if args == ("show", "-s", "--format=%T", "HEAD"):
            return tree
        if args == ("status", "--porcelain=v1", "--untracked-files=all"):
            return ""
        if args == ("remote", "get-url", "origin"):
            return attempt._EXPECTED_ORIGIN
        if args == (
            "ls-remote",
            "--refs",
            "origin",
            feature_ref,
            develop_ref,
        ):
            ls_remote_calls.append(1)
            return remote
        pytest.fail(f"unexpected git read: {args!r}")

    monkeypatch.setattr(attempt, "_git_text", git_text)
    monkeypatch.setattr(attempt, "_git_status", lambda *_args: 0)
    retained_calls = []

    def retained_proof(
        proof_root, *, current_head, current_tree, source_certification_run_id
    ):
        retained_calls.append(
            (proof_root, current_head, current_tree, source_certification_run_id)
        )
        return "{}"

    monkeypatch.setattr(attempt, "_retained_pm_metadata_source_proof", retained_proof)
    authority_calls = []

    def evaluate(repo_root, *, publication_context, **kwargs):
        authority_calls.append((repo_root, publication_context, kwargs))
        checkpoints = tuple(item.name for item in kwargs.get("checkpoints", ()))
        return current_source_authority.AuthorityResult(
            publication_context, head, tree, checkpoints, ()
        )

    monkeypatch.setattr(current_source_authority, "evaluate_source_authority", evaluate)
    metadata_source = attempt._capture_source_identity(
        profile,
        source_certification_run_id=46582202505,
    )

    expected_names = (
        runner.ARCH152_PM1_NAME,
        runner.ARCH152_PM2D_B1_NAME,
        runner.ARCH152_PM_PAR2_NAME,
    )
    expected_specs = tuple(runner._checkpoint_specs()[name] for name in expected_names)
    assert retained_calls == [(root, head, tree, 46582202505)]
    assert metadata_source.source_certification_run_id == 46582202505
    assert [call[1] for call in authority_calls] == [
        current_source_authority.PublicationContext.FEATURE,
        current_source_authority.PublicationContext.PROSPECTIVE_DEVELOP,
    ]
    assert authority_calls[0][2] == {"checkpoints": expected_specs}
    assert authority_calls[1][2] == {}
    assert len(ls_remote_calls) == 2

    authority_calls.clear()
    source_proof_calls = len(retained_calls)
    ls_remote_calls.clear()
    read_source = attempt._capture_source_identity(
        replace(attempt._PM2A_READ_PROFILE, expected_worktree=root)
    )
    assert len(retained_calls) == source_proof_calls
    assert read_source.source_certification_run_id is None
    assert read_source.retained_source_proof_json is None
    assert len(ls_remote_calls) == 1
    assert [call[1] for call in authority_calls] == [
        current_source_authority.PublicationContext.FEATURE,
        current_source_authority.PublicationContext.PROSPECTIVE_DEVELOP,
    ]
    assert authority_calls[0][2] == {}
    assert authority_calls[1][2] == {}
    assert set(attempt._source_record(read_source)) == {
        "repository",
        "branch",
        "head",
        "tree",
        "origin",
        "remote_feature_head",
        "remote_develop_head",
        "feature_authority",
        "prospective_develop_authority",
    }


def test_retained_proof_bounds_docs_suffix_before_full_walk(monkeypatch, tmp_path):
    from scripts import checkpoint_runner as runner
    from scripts import develop_reuse_successor as reuse

    certified_head = "a" * 40
    certified_tree = "b" * 40
    current_head = "d" * 40
    current_tree = "e" * 40
    range_record = {
        "base": "c" * 40,
        "head": certified_head,
        "tree": certified_tree,
        "branch": runner.ARCH152_PM2D_B1_BRANCH,
        "source": "GITHUB_PUSH",
        "changed_paths": ["src/example.py"],
    }
    publication_range = SimpleNamespace(
        head=certified_head,
        tree=certified_tree,
        branch=runner.ARCH152_PM2D_B1_BRANCH,
        source="GITHUB_PUSH",
        changed_paths=("src/example.py",),
        to_record=lambda: range_record,
    )
    route_proof = {
        "repository": runner.SOURCE_REPOSITORY,
        "repository_id": 123,
        "branch": runner.ARCH152_PM2D_B1_BRANCH,
        "run_id": 46582202505,
        "run_attempt": 1,
        "checkpoint": runner.ARCH152_PM_PAR2_NAME,
        "profile": "full",
        "head": certified_head,
        "tree": certified_tree,
        "publication_route": {
            "artifact_id": 15455437586,
            "checkpoint": runner.ARCH152_PM_PAR2_NAME,
            "profile": "full",
            "range": range_record,
        },
    }
    monkeypatch.setattr(
        reuse, "verify_exact_feature_full_run", lambda *_args, **_kwargs: route_proof
    )
    monkeypatch.setattr(
        runner, "range_from_git_objects", lambda *_args: publication_range
    )
    monkeypatch.setattr(attempt, "_git_status", lambda *_args: 0)
    calls = []

    def git_text(_root, *args):
        calls.append(args)
        assert args[:3] == ("rev-list", "--ancestry-path", "--max-count=33")
        return "\n".join(f"{value:040x}" for value in range(33))

    monkeypatch.setattr(attempt, "_git_text", git_text)
    monkeypatch.setattr(
        reuse,
        "_docs_suffix",
        lambda *_args, **_kwargs: pytest.fail("over-cap suffix reached full walk"),
    )

    with pytest.raises(attempt._SourceChanged):
        attempt._retained_pm_metadata_source_proof(
            tmp_path,
            current_head=current_head,
            current_tree=current_tree,
            source_certification_run_id=46582202505,
        )
    assert len(calls) == 1


def test_retained_source_proof_reads_artifact_id_from_nested_publication_route(
    monkeypatch, tmp_path
):
    from tests.runtime.checkpoint_runner.test_ci import _exact_pm_full_run_fixture

    from scripts import checkpoint_runner as runner

    repo, responses, publication_range, run, _jobs, _reuse = _exact_pm_full_run_fixture(
        tmp_path, monkeypatch
    )
    monkeypatch.setattr(
        runner, "_github_ci_source_static_lookup", responses.__getitem__
    )

    proof = json.loads(
        attempt._retained_pm_metadata_source_proof(
            repo,
            current_head=publication_range.head,
            current_tree=publication_range.tree,
            source_certification_run_id=run["id"],
        )
    )

    assert proof["artifact_id"] == 7003
    assert proof["run_id"] == run["id"]
    assert proof["certified_head"] == publication_range.head
    assert proof["certified_tree"] == publication_range.tree
    assert proof["publication_range"] == publication_range.to_record()


def _schema_result(*, status=SchemaQualificationStatus.COMPLETE):
    def fact(
        name: str,
        arguments: dict[str, tuple[str, ...]],
        *,
        account_paths: tuple[str, ...] = (),
        page_paths: tuple[str, ...] = (),
    ) -> ReadToolSchemaFact:
        args = tuple(
            ArgumentSchemaFact(argument, False, types)
            for argument, types in arguments.items()
        )
        account_status = (
            SchemaFieldStatus.PRESENT_OPTIONAL
            if "account_number" in arguments
            else SchemaFieldStatus.ABSENT
        )
        return ReadToolSchemaFact(
            name=name,
            advertised=True,
            input_schema_sha256="1" * 64,
            output_schema_sha256="2" * 64,
            input_arguments_complete=True,
            arguments=args,
            account_argument_status=account_status,
            pagination_arguments=tuple(name for name in arguments if name == "cursor"),
            order_filter_arguments=tuple(
                name for name in arguments if name in {"placed_agent", "created_at_gte"}
            ),
            result_schema_shape_complete=True,
            result_account_binding_paths=account_paths,
            result_pagination_paths=page_paths,
        )

    facts = (
        fact(
            "get_accounts",
            {},
            account_paths=("data.accounts[].account_number",),
        ),
        fact(
            "get_portfolio",
            {"account_number": ("string",)},
            account_paths=("data.account_number",),
        ),
        fact(
            "get_equity_positions",
            {"account_number": ("string",), "cursor": ("null", "string")},
            account_paths=("data.positions[].account_number",),
            page_paths=("data.next",),
        ),
        fact("get_equity_quotes", {"symbols": ("array",)}),
        fact(
            "get_equity_orders",
            {
                "account_number": ("string",),
                "cursor": ("null", "string"),
                "placed_agent": ("string",),
                "created_at_gte": ("string",),
            },
            account_paths=("data.orders[].account_number",),
            page_paths=("data.next",),
        ),
    )
    return CurrentReadSchemaQualification(
        status=status,
        read_tools=facts,
        tools_list_pages=1,
        pagination_complete=True,
        quarantined_tool_count=0,
        order_scope=OrderScopeQualification.SCHEMA_ONLY_UNPROVEN,
    )


def _quote(symbol: str) -> dict[str, object]:
    stamp = (
        (datetime.now(UTC) - timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
    )
    return {
        "data": {
            "results": [
                {
                    "quote": {
                        "symbol": symbol,
                        "state": "active",
                        "has_traded": True,
                        "adjusted_previous_close": "100",
                        "previous_close": "100",
                        "ask_price": "101",
                        "bid_price": "99",
                        "last_trade_price": "100",
                        "last_non_reg_trade_price": None,
                        "venue_ask_time": stamp,
                        "venue_bid_time": stamp,
                        "venue_last_trade_time": stamp,
                        "venue_last_non_reg_trade_time": None,
                    }
                }
            ]
        }
    }


class _FakeRead:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.account_rows = [{"account_number": _ACCOUNT, "agentic_allowed": True}]

    def get_accounts(self):
        self.calls.append("get_accounts")
        return {"data": {"accounts": self.account_rows}}

    def get_portfolio(self, arguments):
        self.calls.append("get_portfolio")
        assert arguments["account_number"] == _ACCOUNT
        return {
            "data": {
                "account_number": _ACCOUNT,
                "total_value": "10100",
                "cash": "10000",
                "equity_value": "100",
                "currency": "USD",
                "buying_power": {
                    "buying_power": "10000",
                    "unleveraged_buying_power": "10000",
                    "display_currency": "USD",
                },
            }
        }

    def get_equity_positions(self, arguments):
        self.calls.append("get_equity_positions")
        assert arguments["account_number"] == _ACCOUNT
        return {
            "data": {
                "account_number": _ACCOUNT,
                "positions": [
                    {
                        "account_number": _ACCOUNT,
                        "symbol": "SPY",
                        "quantity": "1.25",
                        "shares_available_for_sells": "1.0",
                        "average_buy_price": None,
                        "type": "long",
                        "asset_type": "stock",
                    }
                ],
                "next": None,
            }
        }

    def get_equity_quotes(self, arguments):
        self.calls.append("get_equity_quotes")
        return _quote(arguments["symbols"][0])

    def get_equity_orders(self, arguments):
        self.calls.append("get_equity_orders")
        assert arguments["account_number"] == _ACCOUNT
        assert arguments["placed_agent"] == "agentic"
        return {
            "data": {
                "account_number": _ACCOUNT,
                "orders": [],
                "next": None,
            }
        }


class _FakeTransport(_FakeRead):
    _provider_attempt_counts = (
        ("oauth_factory_attempts", 1),
        ("mcp_session_open_attempts", 1),
        ("tools_list_call_attempts", 1),
        ("tools_list_pages_received", 1),
    )


def _prepare(monkeypatch, tmp_path, *, schema=None, reader_factory=None):
    monkeypatch.setattr(
        attempt, "_resolve_attempt_root", lambda: tmp_path.resolve(strict=True)
    )
    monkeypatch.setattr(attempt, "_capture_source_identity", _source)
    events: list[str] = []

    async def qualify(oauth_factory, *, on_attempt=None):
        if on_attempt is not None:
            for event in (
                "oauth_factory",
                "mcp_session",
                "tools_list_call",
                "tools_list_page",
            ):
                on_attempt(event)
        events.append("schema")
        return schema or _schema_result()

    monkeypatch.setattr(attempt, "qualify_current_read_provider", qualify)
    if reader_factory is None:
        monkeypatch.setattr(attempt, "_make_read_transport", lambda _: _FakeTransport())
    else:
        monkeypatch.setattr(attempt, "_make_read_transport", reader_factory)
    return events


def _run_attempt(
    *,
    attempt_id=_ATTEMPT_ID,
    selected_account_fingerprint=_ACCOUNT_FINGERPRINT,
    oauth_factory,
    expected_source_head=None,
    expected_source_tree=None,
):
    source = _source()
    return attempt.run_pm2a_qualification_attempt(
        attempt_id=attempt_id,
        expected_source_head=expected_source_head or source.head,
        expected_source_tree=expected_source_tree or source.tree,
        selected_account_fingerprint=selected_account_fingerprint,
        oauth_factory=oauth_factory,
    )


def test_default_attempt_root_rejects_non_f_drive(monkeypatch) -> None:
    non_f_root = Path(r"C:\Windows")
    assert non_f_root.is_dir()
    monkeypatch.setattr(attempt, "_ATTEMPT_ROOT", non_f_root)

    with pytest.raises(ValueError, match="attempt root rejected"):
        attempt._resolve_attempt_root()


def test_schema_incomplete_reserves_before_provider_and_stops_before_reads(
    monkeypatch, tmp_path
) -> None:
    events = _prepare(
        monkeypatch,
        tmp_path,
        schema=_schema_result(status=SchemaQualificationStatus.INCOMPLETE),
        reader_factory=lambda _: (_ for _ in ()).throw(
            AssertionError("schema failure must stop before read construction")
        ),
    )

    async def qualify_after_reservation(factory, *, on_attempt):
        del factory, on_attempt
        record = tmp_path / f"arch152-pm2a-attempt-{_ATTEMPT_ID}" / "attempt.json"
        events.append("reserved" if record.exists() else "missing")
        return _schema_result(status=SchemaQualificationStatus.INCOMPLETE)

    monkeypatch.setattr(
        attempt, "qualify_current_read_provider", qualify_after_reservation
    )

    result = _run_attempt(
        oauth_factory=lambda: (_ for _ in ()).throw(
            AssertionError("fake qualification must not read credentials")
        ),
    )

    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    reservation = json.loads(
        (tmp_path / f"arch152-pm2a-attempt-{_ATTEMPT_ID}" / "attempt.json").read_text(
            encoding="ascii"
        )
    )
    assert result.status is attempt.QualificationAttemptStatus.SCHEMA_INCOMPLETE
    assert events == ["reserved"]
    assert evidence["read_tools_invoked"] == []
    assert set(evidence["read_tool_invocation_counts"].values()) == {0}
    assert evidence["provider_attempts"]["tools_list_call_attempts"] == 0
    assert evidence["order_scope"] == "SCHEMA_ONLY_UNPROVEN"
    assert reservation["expected_source_head"] == "a" * 40
    assert reservation["expected_source_tree"] == "b" * 40
    assert reservation["selected_account_fingerprint"] == _ACCOUNT_FINGERPRINT
    assert reservation["consumption"] == "CONSUMED_ON_RESERVATION"
    frozen_read_source_fields = {
        "repository",
        "branch",
        "head",
        "tree",
        "origin",
        "remote_feature_head",
        "remote_develop_head",
        "feature_authority",
        "prospective_develop_authority",
    }
    assert set(reservation["source"]) == frozen_read_source_fields
    assert set(evidence["source"]) == frozen_read_source_fields
    assert evidence["effect_attempts"] == {
        "review": 0,
        "placement": 0,
        "cancellation": 0,
        "transfer": 0,
        "other": 0,
    }
    assert _ACCOUNT not in result.evidence_file.read_text(encoding="ascii")


def test_complete_fake_observation_records_only_sanitized_facts(
    monkeypatch, tmp_path
) -> None:
    events = _prepare(monkeypatch, tmp_path)
    result = _run_attempt(
        oauth_factory=lambda: (_ for _ in ()).throw(
            AssertionError("fake attempt must not invoke credentials")
        ),
    )

    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert result.status is attempt.QualificationAttemptStatus.OBSERVED
    assert events == ["schema"]
    assert evidence["account_fingerprint"] == _ACCOUNT_FINGERPRINT
    assert evidence["observed_account_count"] == 1
    assert evidence["eligible_account_count"] == 1
    assert evidence["selected_account_bound"]
    assert evidence["read_tools_invoked"] == list(READ_TOOLS)
    assert evidence["read_tool_invocation_counts"] == dict.fromkeys(READ_TOOLS, 1)
    assert evidence["position_pages"] == {"attempts": 1, "received": 1, "rows": 1}
    assert evidence["order_pages"] == {"attempts": 1, "received": 1, "rows": 0}
    assert evidence["pagination_complete"]
    assert evidence["quotes_available_positions"] == 1
    assert evidence["quotes_fresh_positions"] == 1
    assert evidence["cash_available"]
    assert evidence["buying_power_available"]
    assert evidence["unleveraged_buying_power_available"]
    assert evidence["cash_reservation_semantics"] == "UNKNOWN"
    assert evidence["order_scope"] == "ROBINHOOD_AGENTIC_BOUNDED"
    assert evidence["effect_attempts"]["placement"] == 0
    raw = result.evidence_file.read_text(encoding="ascii")
    assert _ACCOUNT not in raw
    assert "10100" not in raw and "10000" not in raw
    assert "dispatch_authorized" not in raw


@pytest.mark.parametrize("surface_gap", ["placed_agent", "account_echo", "pagination"])
def test_schema_missing_static_account_or_order_filter_arguments_blocks_reads(
    monkeypatch, tmp_path, surface_gap: str
) -> None:
    schema = _schema_result()
    facts = list(schema.read_tools)
    orders = facts[-1]
    if surface_gap == "placed_agent":
        facts[-1] = replace(
            orders,
            arguments=tuple(
                item for item in orders.arguments if item.name != "placed_agent"
            ),
            order_filter_arguments=("created_at_gte",),
        )
    elif surface_gap == "account_echo":
        facts[-1] = replace(orders, result_account_binding_paths=())
    else:
        facts[-1] = replace(orders, result_pagination_paths=())
    schema = CurrentReadSchemaQualification(
        status=schema.status,
        read_tools=tuple(facts),
        tools_list_pages=schema.tools_list_pages,
        pagination_complete=schema.pagination_complete,
        quarantined_tool_count=0,
        order_scope=schema.order_scope,
    )
    _prepare(
        monkeypatch,
        tmp_path,
        schema=schema,
        reader_factory=lambda _: (_ for _ in ()).throw(
            AssertionError("schema surface mismatch must stop before reads")
        ),
    )

    result = _run_attempt(
        oauth_factory=lambda: None,
    )
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))

    assert result.status is attempt.QualificationAttemptStatus.SCHEMA_INCOMPLETE
    assert evidence["reason"] == "CURRENT_READ_SCHEMA_INSUFFICIENT"
    assert evidence["read_tools_invoked"] == []


@pytest.mark.parametrize(
    ("tool_name", "argument_name", "argument_types"),
    [
        ("get_accounts", "synthetic_required_argument", ("string",)),
        ("get_portfolio", "synthetic_required_argument", ("boolean",)),
        ("get_equity_positions", "cursor", ("null", "string")),
        ("get_equity_quotes", "synthetic_required_argument", ("string",)),
        ("get_equity_orders", "cursor", ("null", "string")),
    ],
)
def test_required_argument_missing_from_static_first_call_blocks_all_reads(
    monkeypatch,
    tmp_path,
    tool_name: str,
    argument_name: str,
    argument_types: tuple[str, ...],
) -> None:
    schema = _schema_result()
    facts = list(schema.read_tools)
    index = READ_TOOLS.index(tool_name)
    tool = facts[index]
    arguments = list(tool.arguments)
    existing = next(
        (
            position
            for position, item in enumerate(arguments)
            if item.name == argument_name
        ),
        None,
    )
    required_fact = ArgumentSchemaFact(argument_name, True, argument_types)
    if existing is None:
        arguments.append(required_fact)
    else:
        arguments[existing] = required_fact
    facts[index] = replace(tool, arguments=tuple(arguments))
    schema = replace(schema, read_tools=tuple(facts))

    reader_constructions: list[bool] = []

    def fail_if_transport_constructed(_oauth_factory):
        reader_constructions.append(True)
        raise AssertionError("incompatible first-call schema must stop before reads")

    events = _prepare(
        monkeypatch,
        tmp_path,
        schema=schema,
        reader_factory=fail_if_transport_constructed,
    )

    result = _run_attempt(oauth_factory=lambda: None)

    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert result.status is attempt.QualificationAttemptStatus.SCHEMA_INCOMPLETE
    assert evidence["reason"] == "CURRENT_READ_SCHEMA_INSUFFICIENT"
    assert evidence["read_tools_invoked"] == []
    assert set(evidence["read_tool_invocation_counts"].values()) == {0}
    assert reader_constructions == []
    assert events == ["schema"]


def test_required_arguments_supplied_by_static_first_calls_are_supported() -> None:
    schema = _schema_result()
    facts = list(schema.read_tools)
    required_by_tool = {
        "get_accounts": (),
        "get_portfolio": ("account_number",),
        "get_equity_positions": ("account_number",),
        "get_equity_quotes": ("symbols",),
        "get_equity_orders": (
            "account_number",
            "placed_agent",
            "created_at_gte",
        ),
    }
    for index, tool in enumerate(facts):
        required = set(required_by_tool[tool.name])
        facts[index] = replace(
            tool,
            arguments=tuple(
                replace(argument, required=argument.name in required)
                for argument in tool.arguments
            ),
        )

    assert attempt._schema_supports_current_read_surface(
        replace(schema, read_tools=tuple(facts))
    )


def test_optional_string_only_cursors_support_static_page_calls() -> None:
    schema = _schema_result()
    facts = list(schema.read_tools)
    for index, tool in enumerate(facts):
        if tool.name not in {"get_equity_positions", "get_equity_orders"}:
            continue
        facts[index] = replace(
            tool,
            arguments=tuple(
                replace(argument, types=("string",), required=False)
                if argument.name == "cursor"
                else argument
                for argument in tool.arguments
            ),
        )

    assert attempt._schema_supports_current_read_surface(
        replace(schema, read_tools=tuple(facts))
    )


def test_account_scope_schema_pins_match_only_the_accepted_attempt_baseline() -> None:
    expected = (
        (
            "get_accounts",
            "cd1a463c46d6264134447db17a8c3c7abe5b9a2488c6d759fea66da1f96b133e",
            "34fe12ebeaef18d6be9a31a99a255d8c5d571fe9bbf722d0e5e1b7dfeedc29a3",
        ),
        (
            "get_portfolio",
            "22ef1e9a1124f2e4902e8bd81017f2ed0ce42b0b2ae2f3e2949f8f8589a8c986",
            "58f1626c646854cf8b354c251e39fe999327103724d163108698d7910b16996b",
        ),
        (
            "get_equity_positions",
            "989491d0711a0844cdb991423abb77828ef9db9477c773f9790a19990a624ce6",
            "010ffc0de429a2916fc78792b5cfa2f62d80cab73d6d04d46776c53335ef7bf0",
        ),
        (
            "get_equity_quotes",
            "359dc06d9dcaec8c64bc66a55fcee797698a3ab547df6bf63d1eab659146fe2a",
            "2c9902585f5fd79da4958692eb15cd5b00260992bdb0a0a06c4150b77d3b10f7",
        ),
        (
            "get_equity_orders",
            "a97620b8c7ec6114313473414ea1f3b028d583265619e0fab518a52416157393",
            "676ae79486001b30e08b70e657762d8d7d3409fd27b0c25db3180e970029d712",
        ),
    )
    baseline = attempt.account_scope_schema_fingerprint_baseline()
    assert type(baseline) is tuple
    assert baseline == expected

    schema = _schema_result()
    by_name = {
        name: (input_digest, output_digest)
        for name, input_digest, output_digest in expected
    }
    matching = replace(
        schema,
        read_tools=tuple(
            replace(
                item,
                input_schema_sha256=by_name[item.name][0],
                output_schema_sha256=by_name[item.name][1],
            )
            for item in schema.read_tools
        ),
    )
    assert attempt.account_scope_schema_fingerprints_match(matching)
    drifted_tool = replace(matching.read_tools[0], output_schema_sha256="0" * 64)
    drifted = replace(
        matching,
        read_tools=(drifted_tool, *matching.read_tools[1:]),
    )
    assert not attempt.account_scope_schema_fingerprints_match(drifted)


def test_reviewed_source_head_and_tree_are_required_before_reservation(
    monkeypatch, tmp_path
) -> None:
    events = _prepare(
        monkeypatch,
        tmp_path,
        schema=_schema_result(status=SchemaQualificationStatus.INCOMPLETE),
    )

    result = _run_attempt(
        expected_source_head="d" * 40,
        oauth_factory=lambda: (_ for _ in ()).throw(
            AssertionError("source mismatch must block before credentials")
        ),
    )

    assert result.status is attempt.QualificationAttemptStatus.SOURCE_AUTHORITY_BLOCKED
    assert result.reason == "REVIEWED_SOURCE_MISMATCH"
    assert not (tmp_path / f"arch152-pm2a-attempt-{_ATTEMPT_ID}").exists()
    assert not events


def test_explicit_account_fingerprint_does_not_override_multiple_account_block(
    monkeypatch, tmp_path
) -> None:
    reader = _FakeTransport()
    second_account = "SECOND-SYNTHETIC-ACCOUNT-DO-NOT-PUBLISH"
    reader.account_rows.append(
        {"account_number": second_account, "agentic_allowed": True}
    )
    _prepare(monkeypatch, tmp_path, reader_factory=lambda _: reader)

    result = _run_attempt(oauth_factory=lambda: None)

    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))
    assert result.status is attempt.QualificationAttemptStatus.READ_INCOMPLETE
    assert result.reason == "MULTIPLE_ELIGIBLE_ACCOUNTS"
    assert evidence["account_fingerprint"] == _ACCOUNT_FINGERPRINT
    assert evidence["observed_account_count"] == 2
    assert evidence["eligible_account_count"] == 2
    assert evidence["selected_account_bound"] is False
    assert evidence["read_tools_invoked"] == ["get_accounts"]
    assert evidence["read_tool_invocation_counts"]["get_accounts"] == 1
    assert evidence["read_tool_invocation_counts"]["get_portfolio"] == 0
    assert evidence["position_pages"]["attempts"] == 0
    assert evidence["order_pages"]["attempts"] == 0
    raw = result.evidence_file.read_text(encoding="ascii")
    assert _ACCOUNT not in raw and second_account not in raw
    assert reader.calls == ["get_accounts"]


def test_source_change_after_schema_preflight_blocks_before_read_tools(
    monkeypatch, tmp_path
) -> None:
    _prepare(
        monkeypatch,
        tmp_path,
        reader_factory=lambda _: (_ for _ in ()).throw(
            AssertionError("source change must block read construction")
        ),
    )
    source = _source()
    changed = replace(source, head="d" * 40, tree="e" * 40)
    identities = iter((source, source, changed, changed))
    monkeypatch.setattr(attempt, "_capture_source_identity", lambda: next(identities))

    result = _run_attempt(oauth_factory=lambda: None)
    evidence = json.loads(result.evidence_file.read_text(encoding="ascii"))

    assert (
        result.status
        is attempt.QualificationAttemptStatus.SOURCE_CHANGED_DURING_ATTEMPT
    )
    assert evidence["read_tools_invoked"] == []
    assert evidence["source_stable_after_attempt"] is False


def test_attempt_id_collision_and_crash_reserved_slot_are_never_reused(
    monkeypatch, tmp_path
) -> None:
    events = _prepare(
        monkeypatch,
        tmp_path,
        schema=_schema_result(status=SchemaQualificationStatus.INCOMPLETE),
    )
    first = _run_attempt(
        oauth_factory=lambda: None,
    )
    calls_after_first = len(events)
    second = _run_attempt(
        attempt_id=_ATTEMPT_ID,
        oauth_factory=lambda: (_ for _ in ()).throw(
            AssertionError("consumed attempt must not retry")
        ),
    )

    assert first.status is attempt.QualificationAttemptStatus.SCHEMA_INCOMPLETE
    assert second.status is attempt.QualificationAttemptStatus.ATTEMPT_ALREADY_CONSUMED
    assert len(events) == calls_after_first
    crash_id = "f" * 32
    crash_directory = tmp_path / f"arch152-pm2a-attempt-{crash_id}"
    crash_directory.mkdir()
    (crash_directory / "attempt.json").write_text(
        '{"consumption":"CONSUMED_ON_RESERVATION"}\n', encoding="ascii"
    )
    crashed = _run_attempt(
        attempt_id=crash_id,
        oauth_factory=lambda: (_ for _ in ()).throw(
            AssertionError("crash-reserved attempt must not retry")
        ),
    )
    assert crashed.status is attempt.QualificationAttemptStatus.ATTEMPT_ALREADY_CONSUMED
    assert not (crash_directory / "evidence.json").exists()


def test_account_scope_receipt_accepts_progressing_clock_and_binds_bytes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from trading_bot.portfolio_manager import windows_metadata_worker_entry

    source = replace(_source(), source_certification_run_id=46582202505)
    attempt_dir = tmp_path / "arch152-pm-account-scope-attempt-" / _ATTEMPT_ID
    attempt_dir.mkdir(parents=True)
    evidence = b'{"schema":"synthetic-sanitized"}\n'
    (attempt_dir / "evidence.json").write_bytes(evidence)
    evidence_digest = hashlib.sha256(evidence).hexdigest()
    claim_digest = "e" * 64
    reservation = attempt.PMAccountScopeAttemptReservation(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=source.head,
        expected_source_tree=source.tree,
        selected_account_fingerprint=_ACCOUNT_FINGERPRINT,
        source=source,
        attempt_directory=attempt_dir,
        attempt_record_sha256="d" * 64,
    )
    empty = windows_metadata_worker_entry._empty_account_scope_outcome(
        attempt.PMAccountScopeAttemptOutcome,
        status="CAPTURED_FOR_REVIEW",
        reason="ACCOUNT_SCOPE_OBSERVATION_COMPLETE",
        source_stable=True,
    )
    outcome = replace(
        empty,
        schema_status="MATCHED",
        schema_pages=1,
        schema_tool_count=len(READ_TOOLS),
        schema_counts_exact=True,
        account_selection_bound=True,
        raw_response_correlation_status="VERIFIED_FOR_RECEIVED_RESPONSES",
        position_feed_complete=True,
        order_feed_complete=True,
    )
    ticks = iter((100, 101))
    source_checks: list[int] = []
    monkeypatch.setattr(
        attempt, "_valid_account_scope_reservation", lambda *_a, **_k: True
    )
    monkeypatch.setattr(
        attempt,
        "_pm_account_scope_worker_claim_sha256_from_parent_witness",
        lambda _reservation: claim_digest,
    )

    def source_is_current(_reservation, **_kwargs):
        source_checks.append(1)
        return True

    monkeypatch.setattr(
        attempt, "pm_account_scope_source_is_current", source_is_current
    )
    path, receipt_digest, receipt = attempt.write_pm_account_scope_completion_receipt(
        reservation,
        evidence_sha256=evidence_digest,
        worker_claim_sha256=claim_digest,
        outcome=outcome,
        source_verified_after_worker=True,
        accepted_monotonic_ns=99,
        deadline_monotonic_ns=1_000,
        monotonic_ns=lambda: next(ticks),
    )

    assert receipt.accepted_monotonic_ns == 99
    assert receipt.source_verified_monotonic_ns == 101
    assert source_checks == [1]
    assert receipt.evidence_sha256 == evidence_digest
    assert receipt.receipt_sha256 == receipt_digest
    assert json.loads(path.read_text(encoding="ascii"))["adoptable"] is False


def test_concurrent_attempt_id_has_one_provider_winner(monkeypatch, tmp_path) -> None:
    events: list[str] = []
    event_lock = Lock()
    _prepare(
        monkeypatch,
        tmp_path,
        schema=_schema_result(status=SchemaQualificationStatus.INCOMPLETE),
    )

    async def qualify(factory, *, on_attempt=None):
        with event_lock:
            events.append("provider")
        return _schema_result(status=SchemaQualificationStatus.INCOMPLETE)

    monkeypatch.setattr(attempt, "qualify_current_read_provider", qualify)

    def invoke():
        return _run_attempt(
            oauth_factory=lambda: None,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = tuple(executor.map(lambda _: invoke(), range(2)))

    assert sorted(item.status.value for item in results) == sorted(
        [
            attempt.QualificationAttemptStatus.ATTEMPT_ALREADY_CONSUMED.value,
            attempt.QualificationAttemptStatus.SCHEMA_INCOMPLETE.value,
        ]
    )
    assert events == ["provider"]


def test_account_scope_v2_evidence_persists_diagnostics_and_stays_non_adoptable(
    monkeypatch, tmp_path: Path
) -> None:
    attempt_dir = tmp_path / "arch152-pm-account-scope-attempt-v2"
    attempt_dir.mkdir()
    reservation = attempt.PMAccountScopeAttemptReservation(
        attempt_id="a" * 32,
        expected_source_head="1" * 40,
        expected_source_tree="2" * 40,
        selected_account_fingerprint="3" * 64,
        source=attempt._SourceIdentity(
            repository=str(tmp_path),
            branch="feature/robinhood-portfolio-manager-current",
            head="1" * 40,
            tree="2" * 40,
            origin="https://github.com/callmedraken/ai-trading-bot.git",
            remote_feature_head="1" * 40,
            remote_develop_head="1" * 40,
            feature_authority="PASS",
            prospective_develop_authority="PASS",
            source_certification_run_id=47762051154,
            retained_source_proof_json="{}",
        ),
        attempt_directory=attempt_dir,
        attempt_record_sha256="4" * 64,
    )
    monkeypatch.setattr(
        attempt, "_valid_account_scope_reservation", lambda *_a, **_k: True
    )
    diagnostics = attempt.PMAccountScopeTransportDiagnostics(
        phase="INITIALIZE",
        session_response_validated=False,
        http_status_class="HTTP_200",
        media_type_class="SSE",
        content_encoding_class="IDENTITY",
        validation_stage="SSE_FRAMING",
        rejection_detail="SSE_TRUNCATED_OR_NO_RESPONSE",
        count_basis="EXACT_LOCAL_OBSERVED",
        observed_response_bytes=42,
        observed_sse_events=1,
        observed_sse_messages=0,
        json_responses_validated=0,
        sse_responses_validated=0,
    )
    outcome = attempt.PMAccountScopeAttemptOutcome(
        status="AMBIGUOUS",
        reason="ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
        source_stable=True,
        schema_status="NOT_ATTEMPTED",
        schema_pages=0,
        schema_tool_count=0,
        tools_list_call_attempts=0,
        schema_counts_exact=True,
        account_selection_bound=False,
        raw_response_correlation_status="NOT_ESTABLISHED",
        account_call_attempts=0,
        account_responses=0,
        portfolio_call_attempts=0,
        portfolio_responses=0,
        position_call_attempts=0,
        position_responses=0,
        order_call_attempts=0,
        order_responses=0,
        quote_call_attempts=0,
        quote_responses=0,
        read_tool_call_count=0,
        read_tool_response_count=0,
        request_counts_exact=True,
        account_bound_call_count=0,
        account_count=0,
        eligible_account_count=0,
        position_pages=0,
        position_count=0,
        order_pages=0,
        order_count=0,
        quote_call_count=0,
        portfolio_values_available=None,
        quotes_fresh=None,
        portfolio_echo_observed=None,
        position_echo_observed=None,
        order_echo_observed=None,
        position_feed_complete=False,
        order_feed_complete=False,
        transport_diagnostics=diagnostics,
    )
    path, _digest = attempt.write_pm_account_scope_evidence(
        reservation,
        outcome,
        worker_claim_sha256="5" * 64,
    )
    written = json.loads(path.read_text(encoding="ascii"))
    assert written["schema"] == "arch152-pm-account-scope-observation/v2"
    wire = written["wire_observation"]
    assert wire["wire_policy_version"] == "account-scope-streamable-http/v2"
    assert wire["response_format"] == "JSON_AND_BOUNDED_POST_SSE_NO_GET"
    assert wire["maximum_response_bytes"] == 2_097_152
    assert wire["maximum_sse_events"] == 64
    assert wire["maximum_sse_lines"] == 4_096
    assert wire["maximum_sse_messages_per_response"] == 1
    assert wire["transport_diagnostics"] == diagnostics.to_dict()
    assert written["selected_account_scope"]["adoptable"] is False
    assert (
        written["selected_account_scope"]["orders"]["provider_scope"]
        == "ALL_SOURCE_AND_AGE_COMPLETENESS_UNQUALIFIED"
    )

    header_attempt_dir = tmp_path / "arch152-pm-account-scope-attempt-v2-cl"
    header_attempt_dir.mkdir()
    header_reservation = attempt.PMAccountScopeAttemptReservation(
        **{
            **{
                k: getattr(reservation, k)
                for k in reservation.__dataclass_fields__
                if k != "attempt_directory"
            },
            "attempt_directory": header_attempt_dir,
        }
    )
    header_diag = attempt.PMAccountScopeTransportDiagnostics(
        phase="INITIALIZE",
        session_response_validated=False,
        http_status_class="HTTP_200",
        media_type_class="JSON",
        content_encoding_class="IDENTITY",
        validation_stage="RESPONSE_HEADERS",
        rejection_detail="DECLARED_CONTENT_LENGTH_EXCEEDED",
        count_basis="EXACT_LOCAL_OBSERVED",
        observed_response_bytes=0,
    )
    header_outcome = attempt.PMAccountScopeAttemptOutcome(
        **{
            **{
                k: getattr(outcome, k)
                for k in outcome.__dataclass_fields__
                if k not in {"reason", "transport_diagnostics"}
            },
            "reason": "ACCOUNT_SCOPE_RESPONSE_TOO_LARGE",
            "transport_diagnostics": header_diag,
        }
    )
    header_path, _header_digest = attempt.write_pm_account_scope_evidence(
        header_reservation,
        header_outcome,
        worker_claim_sha256="5" * 64,
    )
    header_written = json.loads(header_path.read_text(encoding="ascii"))
    assert (
        header_written["wire_observation"]["transport_diagnostics"]
        == header_diag.to_dict()
    )

    bad_outcome = attempt.PMAccountScopeAttemptOutcome(
        **{
            **{
                k: getattr(outcome, k)
                for k in outcome.__dataclass_fields__
                if k != "transport_diagnostics"
            },
            "transport_diagnostics": attempt.PMAccountScopeTransportDiagnostics(
                rejection_detail="RAW_PROVIDER_EXCEPTION_TEXT"
            ),
        }
    )
    with pytest.raises(ValueError, match="account-scope outcome rejected"):
        attempt.write_pm_account_scope_evidence(
            reservation,
            bad_outcome,
            worker_claim_sha256="5" * 64,
        )


def test_account_scope_authority_material_matches_v2_streamable_http_policy() -> None:
    authority = attempt._account_scope_authority_material()
    assert authority["schema"] == "arch152-pm-account-scope-authority/v2"
    assert authority["profile"] == "PM_BROKERAGE_ACCOUNT_SCOPE"
    assert (
        authority["schema_baseline_attempt_id"]
        == attempt._ACCOUNT_SCOPE_SCHEMA_BASELINE_ATTEMPT_ID
    )
    assert (
        authority["schema_baseline_packet_evidence_sha256"]
        == attempt._ACCOUNT_SCOPE_SCHEMA_BASELINE_PACKET_EVIDENCE_SHA256
    )
    assert authority["schema_fingerprints"] == {
        name: {"input": input_digest, "output": output_digest}
        for name, input_digest, output_digest in (
            attempt.account_scope_schema_fingerprint_baseline()
        )
    }

    wire_policy = authority["wire_policy"]
    assert isinstance(wire_policy, dict)
    assert "schema" not in wire_policy
    assert (
        wire_policy["wire_policy_version"] == attempt._ACCOUNT_SCOPE_WIRE_POLICY_VERSION
    )
    assert wire_policy["wire_policy_version"] == "account-scope-streamable-http/v2"
    assert wire_policy["read_tools"] == [
        "get_accounts",
        "get_portfolio",
        "get_equity_positions",
        "get_equity_orders",
        "get_equity_quotes",
    ]
    assert wire_policy["response_format"] == "JSON_AND_BOUNDED_POST_SSE_NO_GET"
    assert wire_policy["sse"] == "BOUNDED_POST_RESPONSE_ONLY"
    assert wire_policy["standalone_get_stream"] == "REJECTED"
    assert wire_policy["last_event_id"] == "REJECTED"
    assert wire_policy["resumption"] == "REJECTED"
    assert wire_policy["automatic_retry"] is False
    assert (
        wire_policy["maximum_response_bytes"]
        == attempt._ACCOUNT_SCOPE_MAX_RESPONSE_BYTES
        == 2_097_152
    )
    assert (
        wire_policy["maximum_sse_events"] == attempt._ACCOUNT_SCOPE_MAX_SSE_EVENTS == 64
    )
    assert (
        wire_policy["maximum_sse_lines"]
        == attempt._ACCOUNT_SCOPE_MAX_SSE_LINES
        == 4_096
    )
    assert (
        wire_policy["maximum_sse_messages_per_response"]
        == attempt._ACCOUNT_SCOPE_MAX_SSE_MESSAGES
        == 1
    )

    assert authority["deadlines_seconds"] == {
        "cold_source_preparation": 120,
        "acceptance": 60,
        "per_request": 10,
    }
    assert authority["limits"] == {
        "metadata_pages": 20,
        "account_rows": 100,
        "position_pages": 3,
        "position_rows": 1000,
        "order_pages": 3,
        "order_rows": 300,
        "quote_symbols_per_request": 20,
        "quote_calls": 50,
        "read_tool_calls": 58,
        "sessions": 1,
    }
    assert authority["scope_disposition"] == {
        "provider_order_scope": "CURRENT_PROVIDER_ORDER_SCOPE_UNQUALIFIED",
        "independent_account_corroboration": "NOT_PERFORMED",
        "advanced_orders": "UNKNOWN_OUT_OF_SCOPE",
        "operational_account_exposure": "UNQUALIFIED",
        "adoptable": False,
    }


def test_account_scope_reservation_persists_v2_authority_and_matches_evidence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    resolved_root = tmp_path.resolve(strict=True)
    source = replace(
        _source(),
        source_certification_run_id=47790160261,
        retained_source_proof_json="{}",
    )
    monkeypatch.setattr(attempt, "_resolve_attempt_root", lambda: resolved_root)
    monkeypatch.setattr(attempt, "_capture_source_identity", lambda *_a, **_k: source)

    preparation = attempt.prepare_pm_account_scope_attempt(
        attempt_id=_ATTEMPT_ID,
        expected_source_head=source.head,
        expected_source_tree=source.tree,
        source_certification_run_id=47790160261,
        selected_account_fingerprint=_ACCOUNT_FINGERPRINT,
    )
    assert preparation.status is attempt.PMAccountScopePreparationStatus.READY
    assert preparation.reservation is not None
    reservation = preparation.reservation

    persisted = json.loads(
        (reservation.attempt_directory / "attempt.json").read_text(encoding="ascii")
    )
    expected_authority = attempt._account_scope_authority_material()
    assert persisted["schema"] == "arch152-pm-account-scope-attempt-reservation/v1"
    assert persisted["account_scope_authority"] == expected_authority
    assert attempt._valid_account_scope_reservation(
        reservation, verify_source_proof=False
    )

    monkeypatch.setattr(attempt, "_valid_retained_source_proof", lambda *_a, **_k: True)
    outcome = attempt.PMAccountScopeAttemptOutcome(
        status="AMBIGUOUS",
        reason="ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
        source_stable=True,
        schema_status="NOT_ATTEMPTED",
        schema_pages=0,
        schema_tool_count=0,
        tools_list_call_attempts=0,
        schema_counts_exact=True,
        account_selection_bound=False,
        raw_response_correlation_status="NOT_ESTABLISHED",
        account_call_attempts=0,
        account_responses=0,
        portfolio_call_attempts=0,
        portfolio_responses=0,
        position_call_attempts=0,
        position_responses=0,
        order_call_attempts=0,
        order_responses=0,
        quote_call_attempts=0,
        quote_responses=0,
        read_tool_call_count=0,
        read_tool_response_count=0,
        request_counts_exact=True,
        account_bound_call_count=0,
        account_count=0,
        eligible_account_count=0,
        position_pages=0,
        position_count=0,
        order_pages=0,
        order_count=0,
        quote_call_count=0,
        portfolio_values_available=None,
        quotes_fresh=None,
        portfolio_echo_observed=None,
        position_echo_observed=None,
        order_echo_observed=None,
        position_feed_complete=False,
        order_feed_complete=False,
    )
    evidence_path, _digest = attempt.write_pm_account_scope_evidence(
        reservation,
        outcome,
        worker_claim_sha256="5" * 64,
    )
    evidence = json.loads(evidence_path.read_text(encoding="ascii"))
    wire_obs = evidence["wire_observation"]
    wire_auth = persisted["account_scope_authority"]["wire_policy"]
    assert wire_obs["wire_policy_version"] == wire_auth["wire_policy_version"]
    assert wire_obs["response_format"] == wire_auth["response_format"]
    assert wire_obs["maximum_response_bytes"] == wire_auth["maximum_response_bytes"]
    assert wire_obs["maximum_sse_events"] == wire_auth["maximum_sse_events"]
    assert wire_obs["maximum_sse_lines"] == wire_auth["maximum_sse_lines"]
    assert (
        wire_obs["maximum_sse_messages_per_response"]
        == wire_auth["maximum_sse_messages_per_response"]
    )


def test_account_scope_reservation_validation_rejects_legacy_v1_or_tampered_authority(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    resolved_root = tmp_path.resolve(strict=True)
    source = replace(
        _source(),
        source_certification_run_id=47790160261,
        retained_source_proof_json="{}",
    )
    monkeypatch.setattr(attempt, "_resolve_attempt_root", lambda: resolved_root)
    monkeypatch.setattr(attempt, "_capture_source_identity", lambda *_a, **_k: source)

    def _write_tampered_reservation(
        attempt_id: str, authority_override: dict[str, object]
    ) -> attempt.PMAccountScopeAttemptReservation:
        directory = resolved_root / f"arch152-pm-account-scope-attempt-{attempt_id}"
        directory.mkdir()
        material = {
            "schema": "arch152-pm-account-scope-attempt-reservation/v1",
            "attempt_id": attempt_id,
            "expected_source_head": source.head,
            "expected_source_tree": source.tree,
            "consumption": "CONSUMED_ON_RESERVATION",
            "source": attempt._source_record(source, include_metadata_proof=True),
            "reserved_at_utc": "2026-12-07T00:00:00+00:00",
            "selected_account_fingerprint": _ACCOUNT_FINGERPRINT,
            "account_scope_authority": authority_override,
        }
        raw = (
            json.dumps(
                material,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
            + "\n"
        ).encode("ascii")
        (directory / "attempt.json").write_bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
        return attempt.PMAccountScopeAttemptReservation(
            attempt_id=attempt_id,
            expected_source_head=source.head,
            expected_source_tree=source.tree,
            selected_account_fingerprint=_ACCOUNT_FINGERPRINT,
            source=source,
            attempt_directory=directory,
            attempt_record_sha256=digest,
        )

    legacy_authority = dict(attempt._account_scope_authority_material())
    legacy_authority["schema"] = "arch152-pm-account-scope-authority/v1"
    legacy_authority["wire_policy"] = {
        "schema": "arch152-pm-account-scope-json-wire/v1",
        "read_tools": [
            "get_accounts",
            "get_portfolio",
            "get_equity_positions",
            "get_equity_orders",
            "get_equity_quotes",
        ],
        "response_format": "CORRELATED_JSON_ONLY",
        "sse": "REJECTED",
        "automatic_retry": False,
    }
    legacy_id = "1" * 32
    legacy_reservation = _write_tampered_reservation(legacy_id, legacy_authority)
    assert not attempt._valid_account_scope_reservation(
        legacy_reservation, verify_source_proof=False
    )
    assert (
        attempt._claim_pm_account_scope_worker_attempt_from_parent_witness(
            attempt_id=legacy_id,
            expected_source_head=source.head,
            expected_source_tree=source.tree,
            source_certification_run_id=47790160261,
            selected_account_fingerprint=_ACCOUNT_FINGERPRINT,
            attempt_record_sha256=legacy_reservation.attempt_record_sha256,
        )
        is None
    )

    tampered_authority = attempt._account_scope_authority_material()
    tampered_wire = dict(tampered_authority["wire_policy"])
    tampered_wire["last_event_id"] = "ALLOWED"
    tampered_authority["wire_policy"] = tampered_wire
    tampered_id = "2" * 32
    tampered_reservation = _write_tampered_reservation(tampered_id, tampered_authority)
    assert not attempt._valid_account_scope_reservation(
        tampered_reservation, verify_source_proof=False
    )
    assert (
        attempt._claim_pm_account_scope_worker_attempt_from_parent_witness(
            attempt_id=tampered_id,
            expected_source_head=source.head,
            expected_source_tree=source.tree,
            source_certification_run_id=47790160261,
            selected_account_fingerprint=_ACCOUNT_FINGERPRINT,
            attempt_record_sha256=tampered_reservation.attempt_record_sha256,
        )
        is None
    )
