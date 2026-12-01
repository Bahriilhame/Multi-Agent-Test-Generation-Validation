def test_mbpp_zero_radius():
    assert math.isclose(lateralsuface_cylinder(0, 5), 0, rel_tol=0.001)

def test_mbpp_zero_height():
    assert math.isclose(lateralsuface_cylinder(4, 0), 0, rel_tol=0.001)

def test_mbpp_negative_radius():
    with pytest.raises(ValueError):
        lateralsuface_cylinder(-4, 5)

def test_mbpp_negative_height():
    with pytest.raises(ValueError):
        lateralsuface_cylinder(4, -5)

def test_mbpp_large_dimensions():
    assert math.isclose(lateralsuface_cylinder(1000, 1000), 6283185.307179586, rel_tol=0.001)

def test_mbpp_small_dimensions():
    assert math.isclose(lateralsuface_cylinder(0.1, 0.1), 0.6283185307179586, rel_tol=0.001)
