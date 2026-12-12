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


from calculator import average, clamp

@pytest.mark.smarttest_integration
def test_average_of_clamped_values_matches_manual_computation():
    """Integration: clamp a list of values then compute their average."""
    raw_values = [-5, 0, 5, 15]
    lower, upper = 0, 10
    clamped = [clamp(v, lower, upper) for v in raw_values]
    # Expected: [-5->0, 0->0, 5->5, 15->10] => [0, 0, 5, 10]
    assert clamped == [0, 0, 5, 10]
    assert average(clamped) == pytest.approx((0 + 0 + 5 + 10) / 4)

@pytest.mark.smarttest_integration
def test_average_raises_when_any_clamp_raises():
    """Integration: a clamp that raises should propagate when used in a comprehension."""
    raw_values = [1, 2, 3]
    lower, upper = 5, 3  # invalid bounds, clamp will raise
    with pytest.raises(ValueError) as exc:
        _ = [clamp(v, lower, upper) for v in raw_values]
    assert "lower must not exceed upper" in str(exc.value)



@pytest.mark.smarttest_integration
def test_average_of_mixed_clamped_values_matches_manual_computation():
    """Clamp a mixed list (some below, some within, some above) then average."""
    raw = [-2, 1, 4, 9]
    lower, upper = 0, 5
    clamped = [clamp(v, lower, upper) for v in raw]
    # Expected transformation: [-2→0, 1→1, 4→4, 9→5] => [0, 1, 4, 5]
    
    assert clamped == [0, 1, 4, 5]
    expected_avg = sum(clamped) / len(clamped)
    assert average(clamped) == pytest.approx(expected_avg)

@pytest.mark.smarttest_unit
def test_average_single_element_returns_that_element():
    """Average of a single-item list should equal the item itself."""
    assert average([42]) == 42
    assert average([3.14]) == pytest.approx(3.14)

@pytest.mark.smarttest_unit
def test_clamp_when_lower_equals_upper_returns_that_value():
    """When lower and upper bounds are equal, the result must be that bound
    regardless of the input value."""
    bound = 7
    for val in (-10, 0, 5, 7, 20):
        assert clamp(value=val, lower=bound, upper=bound) == bound
