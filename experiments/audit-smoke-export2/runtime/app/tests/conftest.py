import pytest

from math_service import Calculator


@pytest.fixture
def calculator():
    return Calculator()
