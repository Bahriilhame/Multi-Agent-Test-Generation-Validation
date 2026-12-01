import pytest
from math_service import Calculator
def test_add_generated():
    assert Calculator().add(3, 4) == 7
