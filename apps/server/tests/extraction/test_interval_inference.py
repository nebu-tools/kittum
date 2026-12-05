"""Unit tests for structured interval and adjustment inference from source quotes."""

from kittum.extraction.extract import infer_adjustment, infer_interval
from kittum.extraction.model import ValueInterval


def test_infer_interval_prediction_interval_kind() -> None:
    iv = infer_interval("0.8", ["0.8 (PI 0.6\u20131.2)"], None)
    assert iv == ValueInterval(kind="pi", level=None, lower="0.6", upper="1.2")


def test_infer_interval_ignores_unrelated_percentage_before_interval() -> None:
    iv = infer_interval("0.8", ["20% responded; HR 0.8 (95% CI 0.6\u20131.2)"], None)
    assert iv == ValueInterval(kind="ci", level="95%", lower="0.6", upper="1.2")


def test_infer_interval_credible_interval_and_level() -> None:
    iv = infer_interval("0.75", ["HR 0.75 (90% CrI 0.50 to 1.05)"], None)
    assert iv == ValueInterval(kind="cri", level="90%", lower="0.50", upper="1.05")


def test_infer_interval_negative_bounds() -> None:
    iv = infer_interval("-1.4", ["MD -1.4 (95% CI -2.1 to -0.7)"], None)
    assert iv == ValueInterval(kind="ci", level="95%", lower="-2.1", upper="-0.7")

    iv_unicode = infer_interval("-1.4", ["MD \u22121.4 (95% CI \u22122.1 to \u22120.7)"], None)
    assert iv_unicode == ValueInterval(kind="ci", level="95%", lower="-2.1", upper="-0.7")


def test_infer_interval_iqr_and_range_omit_default_ci_level() -> None:
    iqr = infer_interval("12.3", ["Median 12.3 (IQR 10.1\u201315.4)"], "95%")
    assert iqr == ValueInterval(kind="iqr", level=None, lower="10.1", upper="15.4")

    rng = infer_interval("12.3", ["Median 12.3 (range 8.0\u201319.5)"], "95%")
    assert rng == ValueInterval(kind="range", level=None, lower="8.0", upper="19.5")


def test_infer_interval_returns_none_when_absent() -> None:
    assert infer_interval("0.74", ["Sensitivity estimate was 0.74 in the subgroup."], "95%") is None


def test_infer_adjustment_from_quote() -> None:
    assert infer_adjustment("unadjusted HR 0.80") == "unadjusted"
    assert infer_adjustment("aHR 0.74 (95% CI 0.52\u20130.95)") == "adjusted"
    assert infer_adjustment("HR 0.74 (95% CI 0.52\u20130.95)") is None
