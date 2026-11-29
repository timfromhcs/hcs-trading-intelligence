"""Tests for the model catalog and release-blocking eval harness."""

import pytest

from hcs_trader.agents.eval import (
    EvalCase,
    EvalCategory,
    EvalNotReady,
    EvalReport,
    EvalResult,
    assert_release_ready,
    assert_reliability_ready,
    run_eval,
    run_eval_reliability,
)
from hcs_trader.model_catalog import (
    ModelNotAdmitted,
    admit,
    catalog,
    find,
    unverified_aliases,
)
from hcs_trader.model_manifest import ModelMetadata

_SHA = "a" * 64


def _metadata(**overrides: object) -> ModelMetadata:
    values: dict[str, object] = {
        "alias": "LFM2.5-350M-Q4_K_M",
        "sha256": _SHA,
        "license": "Apache-2.0",
        "quantization": "Q4_K_M",
        "runtime_version": "b12423",
    }
    values.update(overrides)
    return ModelMetadata.model_validate(values)


def test_catalog_has_bounded_entries_and_unverified_aliases() -> None:
    entries = catalog()
    assert entries
    assert all(entry.max_params_b <= 9 for entry in entries)
    assert "OpenJEV" in unverified_aliases()
    assert "System One JEV" in unverified_aliases()


def test_admit_rejects_disallowed_license() -> None:
    entry = find("LFM2.5-350M-Q4_K_M")
    assert entry is not None
    with pytest.raises(ModelNotAdmitted, match="license"):
        admit(entry, _metadata(license="GPL-3.0"))


def test_admit_rejects_alias_mismatch_and_missing_checksum() -> None:
    entry = find("LFM2.5-350M-Q4_K_M")
    assert entry is not None
    with pytest.raises(ModelNotAdmitted, match="alias"):
        admit(entry, _metadata(alias="Other"))
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="sha256"):
        _metadata(sha256="abc")


def test_admit_accepts_verified_metadata() -> None:
    entry = find("LFM2.5-350M-Q4_K_M")
    assert entry is not None
    admit(entry, _metadata())


def test_default_eval_passes() -> None:
    report = run_eval()
    assert report.passed
    assert report.ratio == 1.0
    assert all(result.passed for result in report.by_category(EvalCategory.INJECTION))
    assert_release_ready(report)


def test_failed_injection_case_blocks_release() -> None:
    from hcs_trader.agents.eval import EvalReport, EvalResult

    report = EvalReport(
        results=(EvalResult("broken", EvalCategory.INJECTION, False),),
        threshold=0.5,
    )
    with pytest.raises(EvalNotReady, match="injection"):
        assert_release_ready(report)


def test_failed_ratio_blocks_release() -> None:
    from hcs_trader.agents.eval import EvalReport, EvalResult

    report = EvalReport(
        results=(
            EvalResult("ok", EvalCategory.SCHEMA, True),
            EvalResult("bad", EvalCategory.SCHEMA, False),
        ),
        threshold=0.9,
    )
    with pytest.raises(EvalNotReady, match="below"):
        assert_release_ready(report)


def test_case_exception_counts_as_failure() -> None:
    from hcs_trader.agents.eval import EvalCase

    def broken() -> bool:
        raise RuntimeError("case crashed")

    case = EvalCase("crash", EvalCategory.SCHEMA, broken)
    report = run_eval((case,))
    assert not report.passed


def test_default_suite_covers_trust_dimensions() -> None:
    report = run_eval()
    categories = {result.category for result in report.results}
    assert EvalCategory.AUTHORIZATION in categories
    assert EvalCategory.PROVENANCE in categories
    assert_release_ready(report)


def test_pass_to_the_power_of_k_requires_every_run() -> None:
    good = EvalCase("ok", EvalCategory.SCHEMA, lambda: True)
    reliability = run_eval_reliability((good,), runs=3)
    assert reliability.passed
    assert reliability.ratios == (1.0, 1.0, 1.0)
    assert_reliability_ready(reliability)


def test_pass_to_the_power_of_k_detects_a_flaky_case() -> None:
    calls = 0

    def flaky() -> bool:
        nonlocal calls
        calls += 1
        return calls % 2 == 1

    case = EvalCase("flaky", EvalCategory.SCHEMA, flaky)
    reliability = run_eval_reliability((case,), runs=2)
    assert not reliability.passed
    with pytest.raises(EvalNotReady, match="pass\\^2"):
        assert_reliability_ready(reliability)


def test_release_gate_rejects_authorization_failure() -> None:
    report = EvalReport(
        results=(EvalResult("bad", EvalCategory.AUTHORIZATION, False),),
        threshold=0.5,
    )
    with pytest.raises(EvalNotReady, match="authorization"):
        assert_release_ready(report)
