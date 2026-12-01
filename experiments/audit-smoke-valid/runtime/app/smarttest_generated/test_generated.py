import pytest
from calculator import clamp

def test_generated_clamp_bounds():
    assert clamp(20, 0, 10) == 10

def test_generated_rejects_reversed_bounds():
    with pytest.raises(ValueError):
        clamp(2, 5, 1)
