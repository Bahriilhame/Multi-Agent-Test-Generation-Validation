import pytest

from calculator import clamp

@pytest.mark.smarttest_unit
def test_clamp_clamps_to_lower_bound():
    """When value is below lower, result should be lower."""
    assert clamp(value=-3, lower=0, upper=5) == 0

@pytest.mark.smarttest_unit
def test_clamp_clamps_to_upper_bound():
    """When value is above upper, result should be upper."""
    assert clamp(value=12, lower=0, upper=10) == 10

@pytest.mark.smarttest_unit
def test_clamp_raises_when_lower_exceeds_upper():
    """Branch true: lower > upper should raise ValueError."""
    with pytest.raises(ValueError) as exc:
        clamp(value=5, lower=2, upper=1)
    assert "lower must not exceed upper" in str(exc.value)

@pytest.mark.smarttest_unit
def test_clamp_returns_value_when_within_bounds():
    """Branch false: normal case where lower <= upper and value is inside range."""
    assert clamp(value=7, lower=0, upper=10) == 7
