"""Validate and ground structured relevance-critic responses."""

import ast
import json
import math
import re
from typing import Any

DIMENSIONS = ("contract", "assertions", "edge_cases", "independence")
SEVERITIES = {"critical", "major", "minor"}


def critic_response_json_schema() -> dict[str, Any]:
    """Provider-neutral strict JSON Schema for Critique-Pertinence."""
    issue = {
        "type": "object", "additionalProperties": False,
        "required": ["test_name", "severity", "category", "evidence", "reason", "suggestion"],
        "properties": {
            "test_name": {"type": "string", "maxLength": 120},
            "severity": {"type": "string", "enum": ["critical", "major", "minor"]},
            "category": {"type": "string", "enum": ["test_defect", "source_defect", "environment_defect", "contract_uncertainty"]},
            "evidence": {"type": "string", "maxLength": 240},
            "reason": {"type": "string", "maxLength": 300},
            "suggestion": {"type": "string", "maxLength": 300},
        },
    }
    return {
        "type": "object", "additionalProperties": False,
        "required": ["dimensions", "dimension_justifications", "issues", "summary", "feedback_for_generator", "feedback_for_analyst", "next_iteration_strategy"],
        "properties": {
            "dimensions": {"type": "object", "additionalProperties": False,
                           "required": list(DIMENSIONS), "properties": {
                               name: {"type": "integer", "minimum": 0, "maximum": 25} for name in DIMENSIONS}},
            "dimension_justifications": {"type": "object", "additionalProperties": False,
                                          "required": list(DIMENSIONS), "properties": {
                                              name: {"type": "string", "maxLength": 180} for name in DIMENSIONS}},
            "issues": {"type": "array", "maxItems": 2, "items": issue},
            "summary": {"type": "string", "maxLength": 360},
            "feedback_for_generator": {"type": "array", "maxItems": 1, "items": {"type": "string", "maxLength": 300}},
            "feedback_for_analyst": {"type": "array", "maxItems": 1, "items": {"type": "string", "maxLength": 300}},
            "next_iteration_strategy": {"type": "string", "maxLength": 200},
        },
    }


def validate_critic_response(raw: str, tests_source: str, execution: dict[str, Any] | None = None, *, source_context: str = "", contract_context: str = "") -> dict[str, Any]:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()
    try:
        report = json.loads(text)
    except json.JSONDecodeError:
        decoder = json.JSONDecoder()
        start = text.find("{")
        if start < 0:
            raise ValueError("Critic response contains no JSON object.")
        report, end = decoder.raw_decode(text[start:])
        if text[start + end:].strip():
            raise ValueError("Critic response contains text outside its JSON object.")
    if not isinstance(report, dict):
        raise ValueError("Critic response must be one JSON object.")  # noqa: TRY004 - keep malformed model output in the Critic repair path.
    reported_score = report.get("score")  # Accepted only for replaying historical artifacts.
    dimensions = report.get("dimensions")
    if not isinstance(dimensions, dict):
        raise ValueError("Critic dimensions are missing/invalid.")  # noqa: TRY004 - Critic schema failures use the existing ValueError recovery contract.
    for key in DIMENSIONS:
        value = dimensions.get(key)
        if not isinstance(value, (int, float)) or not 0 <= value <= 25:
            raise ValueError(f"Invalid critic dimension: {key}")
    expected_score = sum(float(dimensions[key]) for key in DIMENSIONS)
    if reported_score is not None and (not isinstance(reported_score, (int, float)) or not 0 <= reported_score <= 100):
        raise ValueError("Legacy critic score is invalid.")
    score_consistent = reported_score is None or abs(float(reported_score) - expected_score) <= 0.5
    justifications = report.get("dimension_justifications", {})
    if not isinstance(justifications, dict):
        raise ValueError("Critic dimension_justifications must be an object.")  # noqa: TRY004 - Critic schema failures use the existing ValueError recovery contract.
    if justifications and any(not isinstance(justifications.get(key), str) or not justifications[key].strip() for key in DIMENSIONS):
        raise ValueError("Critic must justify each score dimension with concise text.")
    score_rationale_conflicts = []
    for key in DIMENSIONS:
        rationale = str(justifications.get(key, ""))
        value = float(dimensions[key])
        if value <= 5 and re.search(r"\b(?:fully|substantially|adequate|sufficient|correct(?:ly)?|independent|no (?:gap|issue|defect|problem|incorrect assertions)|all .*covered|passes?|logic is sound|according to (?:the )?spec|function is pure)\b", rationale, re.IGNORECASE):
            score_rationale_conflicts.append({"dimension": key, "score": value, "justification": rationale,
                                              "reason": "Low dimension conflicts with positive wording in its justification."})
        elif value >= 20 and re.search(r"\b(?:missing|lacks?|does not|doesn't|not covered|insufficient|uncertain|unknown|defect|failure|incorrect)\b", rationale, re.IGNORECASE):
            score_rationale_conflicts.append({"dimension": key, "score": value, "justification": rationale,
                                              "reason": "High dimension conflicts with a stated gap or defect in its justification."})
    tree = ast.parse(tests_source)
    test_nodes = {node.name: node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")}
    names = set(test_nodes)
    execution_text = json.dumps(execution or {}, ensure_ascii=False)
    issues = report.get("issues")
    # Strict provider schema emits at most two findings; accept three while
    # replaying older archived responses written before the compact schema.
    if not isinstance(issues, list) or len(issues) > 3:
        raise TypeError("Critic issues must be a JSON list with at most three findings.")
    grounded, unsupported, refuted, uncertain = [], [], [], []
    source = source_context or (execution or {}).get("source_context", "") or (execution or {}).get("source", "")
    source_callable_names: set[str] = set()
    source_snippets = re.findall(r"```(?:python|py)?\s*\n(.*?)```", source, re.DOTALL | re.IGNORECASE) or [source]
    for snippet in source_snippets:
        try:
            source_tree = ast.parse(snippet)
        except SyntaxError:
            continue
        source_callable_names.update(item.name for item in ast.walk(source_tree)
                                     if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)))

    def contains_evidence(context: str, evidence: str, *, normalize_whitespace: bool = False) -> bool:
        if evidence in context:
            return True
        if not normalize_whitespace:
            return False
        if re.sub(r"\s+", "", evidence) in re.sub(r"\s+", "", context):
            return True
        # LLMs often wrap an exact JSON fact in explanatory prose. Accept only
        # a recognizable key/value fragment from that field, never the prose
        # surrounding it as evidence.
        fact = re.search(r"\b([A-Za-z_][\w.-]*)\s*(?::|=)?\s*(\[\[.*?\]\]|\[[^\]]+\]|\{[^}]+\})", evidence)
        if not fact:
            return False
        normalize_json_fact = lambda value: re.sub(r"[^\w\[\]-]", "", value).casefold()
        fragment = normalize_json_fact(fact.group(1) + fact.group(2))
        normalized_context = normalize_json_fact(context)
        return len(fragment) >= 12 and fragment in normalized_context

    def explicit_integer_contract() -> bool:
        contract = f"{source}\n{contract_context}\n{tests_source}"
        return bool(
            re.search(r"->\s*int\b|\breturn(?:s)?\s+(?:an?\s+)?integer\b|\bmust\s+be\s+an?\s+int(?:eger)?\b|\bexpected\s+type\s*[:=]?\s*int\b|\bisinstance\([^\n,]+,\s*int\)", contract, re.IGNORECASE)
        )

    def inferred_output_type_claim(claim: str) -> bool:
        type_claim = bool(re.search(r"\b(?:integer|int(?:eger)?\s+return|return(?:s)?\s+an?\s+int|must\s+be\s+an?\s+int)\b", claim, re.IGNORECASE))
        return type_claim and not explicit_integer_contract()

    def proven_raise_for_test(node: ast.AST | None, expected_exception: str) -> str | None:
        """Prove simple direct-raise branches exercised inside pytest.raises.

        This deliberately supports only literal arguments and a single name to
        literal comparison: unsupported control flow remains uncertain.
        """
        if node is None or not source:
            return None
        snippets = re.findall(r"```(?:python|py)?\s*\n(.*?)```", source, re.DOTALL | re.IGNORECASE) or [source]
        functions: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
        for snippet in snippets:
            try:
                source_tree = ast.parse(snippet)
            except SyntaxError:
                continue
            functions.update({item.name: item for item in ast.walk(source_tree)
                              if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))})
        passed_names = set((execution or {}).get("generated_passed_tests", []))
        for context in ast.walk(node):
            if not isinstance(context, (ast.With, ast.AsyncWith)):
                continue
            for item in context.items:
                expr = item.context_expr
                if not isinstance(expr, ast.Call) or not expr.args:
                    continue
                context_name = expr.func.attr if isinstance(expr.func, ast.Attribute) else expr.func.id if isinstance(expr.func, ast.Name) else ""
                if context_name not in {"raises", "assertRaises"}:
                    continue
                caught = expr.args[0].id if isinstance(expr.args[0], ast.Name) else ""
                if caught != expected_exception:
                    continue
                for call in (child for body in context.body for child in ast.walk(body) if isinstance(child, ast.Call)):
                    function_name = call.func.attr if isinstance(call.func, ast.Attribute) else call.func.id if isinstance(call.func, ast.Name) else ""
                    function = functions.get(function_name)
                    if function is None:
                        continue
                    bindings: dict[str, Any] = {}
                    positional = [*function.args.posonlyargs, *function.args.args]
                    for argument, value in zip(positional, call.args):
                        if isinstance(value, ast.Constant):
                            bindings[argument.arg] = value.value
                    for keyword in call.keywords:
                        if keyword.arg and isinstance(keyword.value, ast.Constant):
                            bindings[keyword.arg] = keyword.value.value
                    for branch in (child for child in ast.walk(function) if isinstance(child, ast.If) and child.body):
                        raised = branch.body[0]
                        if not isinstance(raised, ast.Raise) or raised.exc is None:
                            continue
                        raised_name = raised.exc.func.id if isinstance(raised.exc, ast.Call) and isinstance(raised.exc.func, ast.Name) else raised.exc.id if isinstance(raised.exc, ast.Name) else ""
                        if raised_name != caught:
                            continue
                        condition = branch.test
                        if not (isinstance(condition, ast.Compare) and len(condition.ops) == 1 and len(condition.comparators) == 1):
                            continue
                        left_node, right_node = condition.left, condition.comparators[0]
                        def literal_value(value, bindings=bindings):
                            if isinstance(value, ast.Constant): return value.value
                            if isinstance(value, ast.Name): return bindings.get(value.id)
                            return None
                        left, right = literal_value(left_node), literal_value(right_node)
                        if left is None or right is None:
                            continue
                        op = condition.ops[0]
                        try:
                            result = (left < right if isinstance(op, ast.Lt) else left <= right if isinstance(op, ast.LtE)
                                      else left > right if isinstance(op, ast.Gt) else left >= right if isinstance(op, ast.GtE)
                                      else left == right if isinstance(op, ast.Eq) else left != right if isinstance(op, ast.NotEq) else None)
                        except TypeError:
                            continue
                        if result is True and (not passed_names or node.name in passed_names):
                            return f"{function_name}({', '.join(f'{key}={value!r}' for key, value in bindings.items())}) satisfies source condition `{ast.unparse(condition)}` and directly raises {caught}; pytest evidence records this test as passed."
        return None

    def arithmetic_result(expression: ast.AST) -> float | int | None:
        """Safely evaluate only literal arithmetic in an assertion oracle."""
        if isinstance(expression, ast.Constant) and isinstance(expression.value, (int, float)) and not isinstance(expression.value, bool):
            return expression.value
        if isinstance(expression, ast.UnaryOp) and isinstance(expression.op, (ast.USub, ast.UAdd)):
            value = arithmetic_result(expression.operand)
            return -value if isinstance(expression.op, ast.USub) and value is not None else value
        if isinstance(expression, ast.BinOp) and isinstance(expression.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod)):
            left, right = arithmetic_result(expression.left), arithmetic_result(expression.right)
            if left is None or right is None:
                return None
            try:
                if isinstance(expression.op, ast.Add): return left + right
                if isinstance(expression.op, ast.Sub): return left - right
                if isinstance(expression.op, ast.Mult): return left * right
                if isinstance(expression.op, ast.Div): return left / right
                if isinstance(expression.op, ast.FloorDiv): return left // right
                return left % right
            except (ArithmeticError, OverflowError):
                return None
        return None

    def source_call_result(call: ast.Call) -> float | int | None:
        """Evaluate a simple source return expression for literal call inputs."""
        if not source:
            return None
        method_name = call.func.attr if isinstance(call.func, ast.Attribute) else call.func.id if isinstance(call.func, ast.Name) else ""
        if not method_name:
            return None
        snippets = re.findall(r"```(?:python|py)?\s*\n(.*?)```", source, re.DOTALL | re.IGNORECASE)
        snippets = snippets or [source]
        function = None
        for snippet in snippets:
            try:
                module = ast.parse(snippet)
            except SyntaxError:
                continue
            function = next((item for item in ast.walk(module) if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == method_name), None)
            if function:
                break
        offset = 1 if isinstance(call.func, ast.Attribute) and function and function.args.args and function.args.args[0].arg in {"self", "cls"} else 0
        if not function or len(function.args.args) < len(call.args) + offset:
            return None
        values = [arithmetic_result(argument) for argument in call.args]
        if any(value is None for value in values):
            return None
        bindings = {arg.arg: value for arg, value in zip(function.args.args[offset:], values)}
        returns = [item.value for item in ast.walk(function) if isinstance(item, ast.Return) and item.value is not None]
        if len(returns) != 1:
            return None

        def evaluate(expression: ast.AST) -> float | int | None:
            if isinstance(expression, ast.Name): return bindings.get(expression.id)
            if isinstance(expression, ast.Constant) and isinstance(expression.value, (int, float)) and not isinstance(expression.value, bool): return expression.value
            if isinstance(expression, ast.UnaryOp) and isinstance(expression.op, (ast.USub, ast.UAdd)):
                value = evaluate(expression.operand)
                return -value if isinstance(expression.op, ast.USub) and value is not None else value
            if isinstance(expression, ast.BinOp) and isinstance(expression.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod)):
                left, right = evaluate(expression.left), evaluate(expression.right)
                if left is None or right is None: return None
                try:
                    if isinstance(expression.op, ast.Add): return left + right
                    if isinstance(expression.op, ast.Sub): return left - right
                    if isinstance(expression.op, ast.Mult): return left * right
                    if isinstance(expression.op, ast.Div): return left / right
                    if isinstance(expression.op, ast.FloorDiv): return left // right
                    return left % right
                except ArithmeticError: return None
            return None
        return evaluate(returns[0])

    def oracle_contradiction(node: ast.AST | None, issue: dict[str, Any]) -> str | None:
        if not node:
            return None
        suggestion = str(issue.get("suggestion", ""))
        expected_match = re.search(r"\b(?:should return|expected(?: value)?(?: is| to be)?|return)\s+(-?\d+(?:\.\d+)?)", str(issue.get("reason", "")) + " " + suggestion, re.IGNORECASE)
        if not expected_match or not re.search(r"\b(?:incorrect|wrong|mismatch|change|correct|fix)\b", str(issue.get("reason", "")) + " " + suggestion, re.IGNORECASE):
            return None
        proposed = float(expected_match.group(1))
        for assertion in (item for item in ast.walk(node) if isinstance(item, ast.Assert)):
            comparison = assertion.test
            if not isinstance(comparison, ast.Compare) or len(comparison.ops) != 1 or not isinstance(comparison.ops[0], ast.Eq):
                continue
            # Exact oracle equality with literal arithmetic, e.g. -10 / -2 == 5.
            left, right = arithmetic_result(comparison.left), arithmetic_result(comparison.comparators[0])
            if (left is not None and right is not None
                    and math.isclose(float(left), float(right), rel_tol=1e-12, abs_tol=1e-12)
                    and not math.isclose(float(right), proposed, rel_tol=1e-12, abs_tol=1e-12)):
                return "The proposed expected value contradicts the assertion's independently evaluable literal oracle."
            for call in (item for item in ast.walk(comparison.left) if isinstance(item, ast.Call)):
                method = call.func.attr if isinstance(call.func, ast.Attribute) else call.func.id if isinstance(call.func, ast.Name) else ""
                if method in {"divide", "div", "division"} and len(call.args) == 2:
                    numerator, denominator = (arithmetic_result(argument) for argument in call.args)
                    asserted = arithmetic_result(comparison.comparators[0])
                    if numerator is not None and denominator not in {None, 0} and asserted is not None:
                        actual = numerator / denominator
                        if math.isclose(float(actual), float(asserted), rel_tol=1e-12, abs_tol=1e-12) and not math.isclose(float(actual), proposed, rel_tol=1e-12, abs_tol=1e-12):
                            return "The proposed expected value contradicts the independently evaluated division inputs and current assertion."
                source_result = source_call_result(call)
                asserted = arithmetic_result(comparison.comparators[0])
                if source_result is not None and asserted is not None and math.isclose(float(source_result), float(asserted), rel_tol=1e-12, abs_tol=1e-12) and not math.isclose(float(source_result), proposed, rel_tol=1e-12, abs_tol=1e-12):
                    return "The proposed expected value contradicts the test's literal inputs evaluated through the supplied source return expression."
        return None

    for issue in issues:
        valid_shape = (
            isinstance(issue, dict)
            and (issue.get("test_name") in names
                 or issue.get("category") == "source_defect" and issue.get("test_name") in source_callable_names
                 or issue.get("test_name") in {"test suite", "pytest collection", "environment"})
            and issue.get("severity") in SEVERITIES
            # Keep legacy stored responses readable; the native Ollama schema
            # requires category for every new Critic response.
            and issue.get("category") in {None, "test_defect", "source_defect", "environment_defect", "contract_uncertainty"}
            and isinstance(issue.get("evidence"), str)
            and bool(issue["evidence"].strip())
            and (
                (issue.get("category") == "source_defect" and contains_evidence(source, issue["evidence"]))
                or (issue.get("category") == "test_defect" and (
                    contains_evidence(tests_source, issue["evidence"])
                    or contains_evidence(execution_text, issue["evidence"], normalize_whitespace=True)))
                or (issue.get("category") == "environment_defect" and contains_evidence(execution_text, issue["evidence"], normalize_whitespace=True))
                or (issue.get("category") == "contract_uncertainty" and any(contains_evidence(context, issue["evidence"], normalize_whitespace=True)
                    for context in (tests_source, source, contract_context, execution_text)))
                or (issue.get("category") is None and (contains_evidence(tests_source, issue["evidence"])
                    or contains_evidence(execution_text, issue["evidence"], normalize_whitespace=True)))
            )
            and isinstance(issue.get("reason"), str)
            and isinstance(issue.get("suggestion"), str)
        )
        if valid_shape:
            node = test_nodes.get(issue["test_name"])
            contradiction = oracle_contradiction(node, issue)
            claim_text = str(issue.get("reason", "")) + " " + str(issue.get("suggestion", ""))
            if inferred_output_type_claim(claim_text):
                valid_shape = False
                uncertain.append({**issue, "category": "contract_uncertainty", "confidence": "low",
                                  "validation": "No explicit integer-output contract was found in source, task context, or tests; output type cannot be inferred from implementation syntax."})
            if not contradiction and re.search(r"(?:does not|doesn't|fails? to) raise", claim_text, re.IGNORECASE):
                exception_names = set(re.findall(r"\b([A-Z][A-Za-z0-9_]*(?:Error|Exception))\b", claim_text))
                contradiction = next((proof for exception_name in exception_names
                                      if (proof := proven_raise_for_test(node, exception_name))), None)
            # A common Critic false positive claims that a passing test misses
            # an invalid-input branch even though its exact call is wrapped in
            # pytest.raises and source evaluation proves the direct raise path.
            # Require both source-backed branch proof and per-test pass evidence.
            if not contradiction and re.search(r"(?:does not|doesn't|fails? to)\s+(?:cover|exercise|test)\b", claim_text, re.IGNORECASE):
                checked_exceptions = {
                    ast.unparse(call.args[0])
                    for call in (ast.walk(node) if node else [])
                    if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and call.func.attr in {"raises", "assertRaises"} and call.args
                }
                contradiction = next((proof for exception_name in checked_exceptions
                                      if (proof := proven_raise_for_test(node, exception_name))), None)
            if (not contradiction and node and issue["test_name"] in set((execution or {}).get("generated_passed_tests", []))
                    and re.search(r"(?:test|assertion)\s+(?:failed|fails|does not pass|did not pass)", claim_text, re.IGNORECASE)):
                contradiction = "The supplied JUnit evidence lists this named generated test as passed; the Critic claims it failed."
            if contradiction:
                valid_shape = False
                refuted.append({**issue, "validation": contradiction, "confidence": "deterministically_refuted"})
            claim = (issue.get("reason", "") + " " + issue.get("suggestion", "")).lower()
            missing_zero_claim = bool(re.search(r"(?:does not|doesn't|not|missing|lacks?|add|cover).{0,70}(?:division by zero|zero denominator|denominator (?:is|equals) zero)", claim, re.IGNORECASE))
            if missing_zero_claim and "exception message" not in claim:
                zero_check_exists = any(
                    isinstance(statement, (ast.With, ast.AsyncWith))
                    and any(isinstance(context_expr, ast.Call) and isinstance(context_expr.func, ast.Attribute) and context_expr.func.attr == "raises" and context_expr.args and ast.unparse(context_expr.args[0]) == "ZeroDivisionError" for item in statement.items for context_expr in [item.context_expr])
                    and any(isinstance(context_call, ast.Call)
                            and (context_call.func.attr if isinstance(context_call.func, ast.Attribute) else context_call.func.id if isinstance(context_call.func, ast.Name) else "") in {"divide", "div", "division"}
                            and len(context_call.args) >= 2 and arithmetic_result(context_call.args[1]) == 0
                            for body_node in statement.body for context_call in ast.walk(body_node))
                    for statement in ast.walk(tree)
                )
                if zero_check_exists:
                    valid_shape = False
                    refuted.append({**issue, "validation": "The generated suite already tests division by zero with an explicit ZeroDivisionError check.", "confidence": "deterministically_refuted"})
            denies_exception_check = bool(re.search(r"(?:does not|doesn't|fails to|lacks?|missing|not)\b.{0,100}\b(?:verify|test|check|raise|exception)", claim))
            named_exceptions = set(re.findall(r"\b([A-Z][A-Za-z0-9_]*(?:Error|Exception))\b", issue.get("reason", "") + " " + issue.get("suggestion", "")))
            checked_exceptions = {
                ast.unparse(call.args[0])
                for call in (ast.walk(node) if node else [])
                if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and call.func.attr == "raises" and call.args
            }
            if denies_exception_check and named_exceptions.intersection(checked_exceptions):
                valid_shape = False
                if not any(item.get("test_name") == issue.get("test_name") and item.get("evidence") == issue.get("evidence") for item in refuted):
                    refuted.append({**issue, "validation": "The test contains an explicit pytest.raises/assertRaises check for the named exception.", "confidence": "deterministically_refuted"})
            # Reject a self-contradicting "wrong expected value" issue when
            # its proposed replacement is exactly the literal already asserted.
            recommendation = issue.get("suggestion", "")
            # Reject advice that quotes the exact assertion already present.
            suggested_assertions = re.findall(r"\bassert\s+([^\n]+)", recommendation)
            existing_assertions = {
                ast.unparse(assertion.test).strip()
                for assertion in (ast.walk(node) if node else [])
                if isinstance(assertion, ast.Assert)
            }
            normalize_assertion = lambda value: re.sub(r"\s+", "", value)
            if any(
                normalize_assertion(existing) in normalize_assertion(candidate)
                for candidate in suggested_assertions
                for existing in existing_assertions
            ):
                valid_shape = False
                refuted.append({**issue, "validation": "The suggested assertion repeats the existing assertion and therefore does not correct it.", "confidence": "deterministically_refuted"})
            expected_claim = bool(re.search(r"\b(?:wrong|incorrect|mismatch)\b.{0,80}\bexpected\b|\bexpected\b.{0,80}\b(?:wrong|incorrect|mismatch)\b", issue.get("reason", ""), re.IGNORECASE))
            expected_value_supported = False
            if expected_claim:
                proposed_match = re.search(r"\bassert\s+[^\n]*?==\s*(-?\d+(?:\.\d+)?)", recommendation)
                if not proposed_match:
                    proposed_match = re.search(r"\b(?:change|set|correct|replace)\b.{0,80}\bexpected(?:\s+value)?\b.{0,40}?\bto\s+(-?\d+(?:\.\d+)?)", recommendation, re.IGNORECASE)
                proposed_value = float(proposed_match.group(1)) if proposed_match else None
                if proposed_value is not None and node:
                    for assertion in (item for item in ast.walk(node) if isinstance(item, ast.Assert) and isinstance(item.test, ast.Compare)):
                        comparison = assertion.test
                        if len(comparison.ops) != 1 or not isinstance(comparison.ops[0], ast.Eq):
                            continue
                        expected_now = arithmetic_result(comparison.comparators[0])
                        for call in (item for item in ast.walk(comparison.left) if isinstance(item, ast.Call)):
                            source_value = source_call_result(call)
                            if source_value is not None and math.isclose(float(source_value), proposed_value, rel_tol=1e-12, abs_tol=1e-12) and expected_now is not None and not math.isclose(float(source_value), float(expected_now), rel_tol=1e-12, abs_tol=1e-12):
                                expected_value_supported = True
                suggested = re.search(r"\b(?:change|set|correct|replace)\b.{0,80}\bexpected(?:\s+value)?\b.{0,40}?\bto\s+(-?\d+(?:\.\d+)?|True|False|None)\b", recommendation, re.IGNORECASE)
                if suggested and node:
                    suggestion_value = suggested.group(1)
                    asserted_literals = set()
                    for assertion in (item for item in ast.walk(node) if isinstance(item, ast.Assert)):
                        for comparison in ast.walk(assertion):
                            if not isinstance(comparison, ast.Compare) or len(comparison.ops) != 1 or not isinstance(comparison.ops[0], (ast.Eq, ast.Is)):
                                continue
                            for literal in comparison.comparators:
                                if isinstance(literal, ast.Constant):
                                    asserted_literals.add(str(literal.value).lower())
                    # A passing test plus no contract/source evidence is not
                    # enough to justify changing its oracle. Reject proposals
                    # that merely replace its asserted literal with another.
                    if asserted_literals and suggestion_value.lower() not in asserted_literals:
                        # Kept for review as a low-confidence contract question
                        # below; a model's unsupported claim is not a repair.
                        pass
                    elif suggestion_value.lower() in asserted_literals:
                        valid_shape = False
                        refuted.append({**issue, "validation": "The suggested expected value is already the literal asserted by the test; this recommendation is a no-op, not a test defect.", "confidence": "deterministically_refuted"})
        if valid_shape:
            normalized_issue = dict(issue)
            category = normalized_issue.get("category")
            if category not in {"test_defect", "source_defect", "environment_defect", "contract_uncertainty"}:
                normalized_issue["category"] = "test_defect" if normalized_issue.get("test_name") in names else "contract_uncertainty"
            if expected_claim and not contradiction and not expected_value_supported:
                normalized_issue["category"] = "contract_uncertainty"
                normalized_issue["confidence"] = "low"
                normalized_issue["reason"] = "Unverified expected-value claim: supplied test/source evidence does not establish that the current oracle is wrong. " + str(normalized_issue.get("reason", ""))
                uncertain.append(normalized_issue)
            else:
                normalized_issue.setdefault("confidence", "high" if normalized_issue.get("severity") == "critical" else "medium")
            if "exception message" in claim and any(
                isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "raises"
                for call in ast.walk(node) if node
            ):
                normalized_issue["severity"] = "minor"
                normalized_issue["confidence"] = "low"
                normalized_issue["reason"] = "Optional strengthening: the exception type is asserted; checking its message is not required by the visible tests. " + str(normalized_issue.get("reason", ""))
            grounded.append(normalized_issue)
        else:
            already_uncertain = any(item.get("test_name") == issue.get("test_name") and item.get("evidence") == issue.get("evidence") for item in uncertain)
            if not already_uncertain and not any(item.get("test_name") == issue.get("test_name") and item.get("evidence") == issue.get("evidence") for item in refuted):
                unsupported.append(issue)
    return {
        # Dimension values are the auditable rubric. Keep them and normalize
        # the aggregate instead of discarding useful findings when a small
        # model mis-adds its total score.
        "score": round(expected_score, 2),
        "reported_score": round(float(reported_score), 2) if reported_score is not None else None,
        "score_consistent": score_consistent,
        "score_rationale_consistent": not bool(score_rationale_conflicts),
        "score_rationale_conflicts": score_rationale_conflicts,
        "dimensions": {key: round(float(dimensions[key]), 2) for key in DIMENSIONS},
        "dimension_justifications": {key: str(justifications.get(key, ""))[:500] for key in DIMENSIONS},
        "issues": grounded,
        "unsupported_issues": unsupported,
        "refuted_issues": refuted,
        "uncertain_issues": uncertain,
        "uncertainty_reasons": [str(item.get("validation") or item.get("reason") or "The supplied evidence does not establish this claim.")[:400] for item in uncertain],
        "summary": str(report.get("summary", ""))[:2000],
        "feedback_for_generator": [str(item)[:1000] for item in report.get("feedback_for_generator", []) if isinstance(item, str)][:12],
        "feedback_for_analyst": [str(item)[:1000] for item in report.get("feedback_for_analyst", []) if isinstance(item, str)][:12],
        "next_iteration_strategy": str(report.get("next_iteration_strategy", ""))[:1000],
    }


def deterministic_independence_score(tests_source: str, fixture_context: str = "") -> int | None:
    """Score only independence properties that can be established statically."""
    try:
        tests_tree = ast.parse(tests_source)
        fixture_snippets = re.findall(r"```(?:python|py)?\s*\n(.*?)```", fixture_context, re.DOTALL | re.IGNORECASE) if fixture_context else []
        fixture_tree = ast.Module(body=[], type_ignores=[])
        for snippet in fixture_snippets or ([fixture_context] if fixture_context else []):
            try:
                fixture_tree.body.extend(ast.parse(snippet).body)
            except SyntaxError:
                continue
    except SyntaxError:
        return None
    tests = [node for node in ast.walk(tests_tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")]
    if not tests:
        return None
    names = {node.name for node in tests}
    for test in tests:
        if any(isinstance(node, ast.Global) for node in ast.walk(test)):
            return 0
        if any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in names for node in ast.walk(test)):
            return 0
    mutable_globals = set()
    for node in tests_tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, (ast.List, ast.Dict, ast.Set)):
            mutable_globals.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.value, (ast.List, ast.Dict, ast.Set)) and isinstance(node.target, ast.Name):
            mutable_globals.add(node.target.id)
    if mutable_globals and any(isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in mutable_globals for test in tests for node in ast.walk(test)):
        return 0
    scopes: dict[str, str] = {"tmp_path": "function", "tmp_path_factory": "session", "monkeypatch": "function", "capsys": "function", "capfd": "function"}
    if fixture_tree:
        for node in ast.walk(fixture_tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            fixture = next((decorator for decorator in node.decorator_list if (isinstance(decorator, ast.Name) and decorator.id == "fixture") or (isinstance(decorator, ast.Attribute) and decorator.attr == "fixture") or isinstance(decorator, ast.Call) and ((isinstance(decorator.func, ast.Attribute) and decorator.func.attr == "fixture") or (isinstance(decorator.func, ast.Name) and decorator.func.id == "fixture"))), None)
            if fixture:
                scope = next((keyword.value.value for keyword in fixture.keywords if keyword.arg == "scope" and isinstance(keyword.value, ast.Constant)), "function") if isinstance(fixture, ast.Call) else "function"
                scopes[node.name] = str(scope)
    dependencies = {argument.arg for test in tests for argument in test.args.args if argument.arg not in {"self", "cls"}}
    if dependencies and not dependencies.issubset(scopes):
        return None
    if any(scopes.get(name) in {"class", "module", "package", "session"} for name in dependencies):
        return 0
    return 25
