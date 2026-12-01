# Generic mutation testing — résultat invalide

- Status: `invalid`
- Generated/executed: 3/3
- Killed: 3
- Survived: 0
- Timeouts: 0
- Mutation score: **non valide** (ne pas interpréter)

Cause : la copie du projet n'incluait pas `tests/conftest.py`; les cinq tests ont tous échoué à la mise en place avec `fixture 'calculator' not found`. Les mutations n'ont donc jamais été évaluées. Le code corrigé garde désormais les tests et leurs fixtures et rejette les erreurs de collecte; relancer quand le daemon Docker sera disponible.

| ID | File | Mutation | Status | Failing generated tests |
|---|---|---|---|---|
| M001 | `src\math_service\core.py` | `('Add', 3, 'operator')` | killed | test_divide_by_zero, test_divide_negative_values, test_divide_positive_values, test_require_non_negative_negative_value, test_require_non_negative_positive_value |
| M002 | `src\math_service\core.py` | `('Eq', 6, 'compare:0')` | killed | test_divide_by_zero, test_divide_negative_values, test_divide_positive_values, test_require_non_negative_negative_value, test_require_non_negative_positive_value |
| M003 | `src\math_service\core.py` | `('Div', 8, 'operator')` | killed | test_divide_by_zero, test_divide_negative_values, test_divide_positive_values, test_require_non_negative_negative_value, test_require_non_negative_positive_value |
