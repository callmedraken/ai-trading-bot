from pathlib import Path

import pytest
from tests.portfolio_manager.test_historical_research import _FakeTransport

from trading_bot.portfolio_manager.historical_research import compose_historical_bundle
from trading_bot.portfolio_manager.historical_research_custody import (
    HistoricalResearchCustodyError,
    HistoricalResearchManifest,
    write_manifest,
)


def _manifest(bundle, **overrides):
    values = {
        "source_head": "a" * 40,
        "source_tree": "b" * 40,
        "source_version": "PM-PAR6-HISTORICAL-RESEARCH-V1",
        "bundle_identity": bundle.identity,
        "signal_dataset_identity": bundle.signal.identity,
        "execution_dataset_identity": bundle.execution.identity,
        "receipt_material": bundle.receipts,
        "rights_status": "OPEN_UNQUALIFIED",
        "rights_version": "PAR5-ALPACA-REVIEW-V1",
        "retention_scope": "RETENTION_UNSPECIFIED",
        "correction_scope": "CAPTURE_TIME_REVISED_NO_PIT_VINTAGE",
        "listing_scope": "FIXED_EIGHT_SYMBOL_ETF_UNIVERSE",
        "action_scope": "NO_CORPORATE_ACTIONS_ADMITTED",
    }
    values.update(overrides)
    return HistoricalResearchManifest(**values)


def test_manifest_is_synthetic_only_and_contains_nonsecret_receipts(
    tmp_path: Path,
) -> None:
    bundle = compose_historical_bundle(_FakeTransport())
    manifest = HistoricalResearchManifest.from_bundle(
        bundle,
        source_head="a" * 40,
        source_tree="b" * 40,
        rights_version="PAR5-ALPACA-REVIEW-V1",
    )
    body = manifest.to_json()
    assert manifest.qualification == "SYNTHETIC_ONLY"
    assert manifest.to_dict()["request_count"] == 16
    assert b"next_page_token" not in body
    assert b"api_secret" not in body
    assert manifest.manifest_identity

    path = tmp_path / "manifest.json"
    write_manifest(path, manifest)
    assert path.read_bytes() == body
    with pytest.raises(HistoricalResearchCustodyError, match="create-only"):
        write_manifest(path, manifest)


def test_manifest_rejects_qualified_rights_or_non_synthetic_status(
    tmp_path: Path,
) -> None:
    bundle = compose_historical_bundle(_FakeTransport())
    with pytest.raises(HistoricalResearchCustodyError, match="unqualified OPEN"):
        HistoricalResearchManifest(
            "a" * 40,
            "b" * 40,
            "PM-PAR6-HISTORICAL-RESEARCH-V1",
            bundle.identity,
            bundle.signal.identity,
            bundle.execution.identity,
            bundle.receipts,
            "QUALIFIED_OPEN",
            "PAR5-ALPACA-REVIEW-V1",
            "RETENTION_UNSPECIFIED",
            "CAPTURE_TIME_REVISED_NO_PIT_VINTAGE",
            "FIXED_EIGHT_SYMBOL_ETF_UNIVERSE",
            "NO_CORPORATE_ACTIONS_ADMITTED",
        )


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("source_version", "OTHER-SOURCE-V1", "source version"),
        ("correction_scope", "OTHER-CORRECTION", "correction scope"),
        ("listing_scope", "OTHER-LISTING", "listing scope"),
        ("action_scope", "OTHER-ACTIONS", "corporate-action scope"),
    ],
)
def test_manifest_rejects_exact_scope_or_source_version_drift(
    field: str,
    value: str,
    message: str,
) -> None:
    bundle = compose_historical_bundle(_FakeTransport())
    with pytest.raises(HistoricalResearchCustodyError, match=message):
        _manifest(bundle, **{field: value})
