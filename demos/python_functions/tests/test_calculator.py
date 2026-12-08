import pytest

from calculator import average


@pytest.mark.smarttest_unit
def test_average_of_values():
    assert average([2, 4, 6]) == 4


@pytest.mark.smarttest_unit
def test_average_rejects_empty_input():
    with pytest.raises(ValueError):
        average([])
