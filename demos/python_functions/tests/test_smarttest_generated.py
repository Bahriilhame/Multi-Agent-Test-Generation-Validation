import pytest

from calculator import clamp

@pytest.mark.smarttest_unit
def test_clamp_above_upper_bound():
    assert clamp(9, 3, 7) == 7
