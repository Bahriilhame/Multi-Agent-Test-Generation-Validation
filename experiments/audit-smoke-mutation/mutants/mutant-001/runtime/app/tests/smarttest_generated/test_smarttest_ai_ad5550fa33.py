import pytest
from math_service import require_non_negative

def test_divide_by_zero(calculator):
    with pytest.raises(ZeroDivisionError):
        calculator.divide(10, 0)

def test_require_non_negative_positive_value(calculator):
    assert require_non_negative(5) == 5

def test_require_non_negative_negative_value(calculator):
    with pytest.raises(ValueError) as e:
        require_non_negative(-1)
    assert str(e.value) == 'value must be non-negative'

def test_divide_negative_values(calculator):
    assert calculator.divide(-10, -2) == 5

def test_divide_positive_values(calculator):
    assert calculator.divide(10, 2) == 5
