from solution import intersection

def test_intersection_single_point():
    # Intersect at exactly one point -> length 0, should be "NO"
    assert intersection((5, 5), (5, 5)) == "NO"

def test_intersection_length_one_not_prime():
    # Overlap length 1 (not prime) -> "NO"
    assert intersection((0, 2), (1, 2)) == "NO"

def test_intersection_length_two_is_prime():
    # Overlap length 2 (prime) -> "YES"
    assert intersection((0, 3), (1, 4)) == "YES"

def test_intersection_no_overlap_negative_length():
    # Intervals do not overlap -> length negative, should be "NO"
    assert intersection((0, 1), (2, 3)) == "NO"

def test_intersection_large_prime_length():
    # Overlap length 13 (prime) -> "YES"
    assert intersection((0, 20), (7, 20)) == "YES"

def test_intersection_zero_length_when_touching():
    # Intervals touch at the border, length 0 -> "NO"
    assert intersection((1, 3), (3, 5)) == "NO"
