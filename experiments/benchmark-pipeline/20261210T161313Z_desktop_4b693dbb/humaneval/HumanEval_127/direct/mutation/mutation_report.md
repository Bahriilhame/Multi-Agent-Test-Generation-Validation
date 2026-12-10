# Generic mutation testing

- Status: `completed`
- Generated/executed: 3/3
- Killed: 3
- Survived: 0
- Timeouts: 0
- Mutation score: 100.0%

| ID | File | Mutation | Status | Failing generated tests |
|---|---|---|---|---|
| M001 | `solution.py` | `('Eq', 23, 'compare:0')` | killed | test_length_one_not_prime, test_prime_length_three, test_prime_length_two |
| M002 | `solution.py` | `('Constant', 24, 'literal')` | killed | test_length_one_not_prime |
| M003 | `solution.py` | `('Mod', 28, 'operator')` | killed | test_nonprime_length_four |
