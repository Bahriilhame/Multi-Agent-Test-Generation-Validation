from solution import intersection

def check_holdout(candidate):
    assert candidate((1, 2), (2, 3)) == "NO"
    assert candidate((-3, -1), (-5, 5)) == "YES"
    assert candidate((1, 2), (1, 2)) == "NO"
    assert candidate((-2, -2), (-3, -2)) == "NO"

def test_humaneval_holdout():
    check_holdout(intersection)
