from __future__ import annotations

import ast

import pytest

from scripts import arch_lint


def _rules(code: str) -> set[str]:
    violations = arch_lint._check_silent_errors("src/app.py", ast.parse(code))
    return {item.rule for item in violations}


def _has_rule(code: str, rule: str) -> bool:
    return rule in _rules(code)


def test_blocks_pass_and_bare_except() -> None:
    bare = "def f():\n    try:\n        return 1\n    except:\n        pass\n"
    broad = "def f():\n    try:\n        return 1\n    except Exception:\n        pass\n"
    assert _has_rule(bare, "BAN_SILENT_EXCEPT")
    assert _has_rule(broad, "BAN_SILENT_EXCEPT")


@pytest.mark.parametrize(
    "body",
    [
        "return",
        "return None",
        "return []",
        "return {}",
        "return ()",
        "return ''",
        "return b''",
        "return 0",
        "return False",
        "return dict()",
        "return list()",
        "return set()",
        "return None or {}",
        "return {} or None",
    ],
)
def test_blocks_empty_returns(body: str) -> None:
    code = f"def f():\n    try:\n        return 1\n    except Exception:\n        {body}\n"
    assert _has_rule(code, "BAN_SILENT_EXCEPT")


def test_blocks_conditional_and_dead_branch_raise() -> None:
    cases = [
        (
            "def f():\n    try:\n        return 1\n    except Exception:\n"
            "        if should_retry():\n            raise\n        pass\n"
        ),
        (
            "def f():\n    try:\n        return 1\n    except Exception:\n"
            "        if False:\n            raise\n"
        ),
        (
            "def f():\n    try:\n        return 1\n    except Exception as exc:\n"
            "        if isinstance(exc, ValueError):\n            raise\n"
        ),
    ]
    for code in cases:
        assert _has_rule(code, "BAN_SILENT_EXCEPT"), code


def test_blocks_suppress_and_finally_override() -> None:
    suppress_code = (
        "def f():\n    try:\n        return 1\n    except Exception:\n"
        "        with contextlib.suppress(Exception):\n            raise\n"
    )
    finally_code = (
        "def f():\n    try:\n        return 1\n    except Exception:\n"
        "        try:\n            raise RuntimeError('x')\n"
        "        finally:\n            return None\n"
    )
    assert _has_rule(suppress_code, "BAN_SILENT_EXCEPT")
    assert _has_rule(finally_code, "BAN_SILENT_EXCEPT")


def test_blocks_non_handling_calls() -> None:
    cases = [
        "def f():\n    try:\n        return 1\n    except Exception:\n        math.log(2)\n",
        "def f():\n    try:\n        return 1\n    except Exception:\n"
        "        logging.getLogger(__name__)\n",
        "def f():\n    try:\n        return 1\n    except Exception:\n"
        "        x = 1\n        return None\n",
    ]
    for code in cases:
        assert _has_rule(code, "BAN_SILENT_EXCEPT"), code


def test_allows_real_handling() -> None:
    cases = [
        "def f():\n    try:\n        return 1\n    except Exception:\n        raise\n",
        "def f():\n    try:\n        return 1\n    except Exception:\n"
        "        logger.exception('boom')\n",
        "def f():\n    try:\n        return 1\n    except Exception:\n"
        "        return {'error': 'x'}\n",
        "def f():\n    try:\n        return 1\n    except Exception as exc:\n"
        "        self._send_json(400, {'error': str(exc)})\n        return\n",
        "def f():\n    try:\n        return 1\n    except KeyboardInterrupt:\n        pass\n",
        "def f():\n    try:\n        return 1\n    except SystemExit:\n        pass\n",
        "def f():\n    try:\n        return 1\n    except Exception:\n"
        "        logger.warning('retry')\n        return None\n",
    ]
    for code in cases:
        assert not _has_rule(code, "BAN_SILENT_EXCEPT"), code


def test_blocks_trystar_silent_handler() -> None:
    code = (
        "def f():\n    try:\n        return 1\n    except* Exception:\n        pass\n"
    )
    assert _has_rule(code, "BAN_SILENT_EXCEPT")


def test_blocks_existing_helper_behavior() -> None:
    body = ast.parse(
        "try:\n    risky()\nexcept Exception:\n    if should_retry():\n        raise\n    pass\n"
    ).body[0]
    assert isinstance(body, ast.Try)
    handler = body.handlers[0]
    assert not arch_lint._body_has_handling(handler.body)


def test_silent_4xx_conditions() -> None:
    cases = [
        "def f(resp):\n    if resp.status_code == 404:\n        pass\n",
        "def f(resp):\n    if 399 < resp.status_code < 500:\n        pass\n",
        "def f(resp):\n    import http\n"
        "    if resp.status_code == http.HTTPStatus.NOT_FOUND:\n        pass\n",
        "def f(resp):\n    from http import HTTPStatus\n"
        "    if resp.status_code == HTTPStatus.NOT_FOUND.value:\n        pass\n",
        "def f(resp):\n    if resp.status_code in range(400, 500):\n        pass\n",
        "def f(resp):\n    import http.client\n"
        "    if resp.status_code == http.client.NOT_FOUND:\n        pass\n",
        "def f(resp):\n    if resp.status_code >= 500 or should_skip():\n        pass\n",
        "def f(resp):\n    logger.info('x')\n    if resp.status_code == 404:\n        pass\n",
        "def f(resp):\n    if 404 != resp.status_code:\n"
        "        raise RuntimeError('err')\n    return None\n",
        "def f(resp):\n    if resp.status_code // 100 != 4:\n"
        "        raise RuntimeError('err')\n    return None\n",
    ]
    for code in cases:
        assert _has_rule(code, "BAN_SILENT_4XX"), code


def test_4xx_detection_survives_previous_handling_calls() -> None:
    cases = [
        "def f(resp):\n    logger.info('x')\n    if resp.status_code == 404:\n        pass\n",
        "def f(resp):\n    resp.raise_for_status()\n"
        "    if resp.status_code == 404:\n        pass\n",
        "def f(resp):\n    if flag:\n        logger.info('a')\n    else:\n"
        "        logger.debug('b')\n"
        "    if resp.status_code == 404:\n        pass\n",
    ]
    for code in cases:
        assert _has_rule(code, "BAN_SILENT_4XX"), code


def test_silent_4xx_in_http_error_handler() -> None:
    code = (
        "import urllib.error\n"
        "def fetch():\n"
        "    try:\n"
        "        return 1\n"
        "    except urllib.error.HTTPError as err:\n"
        "        if err.code >= 500:\n"
        "            raise\n"
        "        return None\n"
    )
    assert _has_rule(code, "BAN_SILENT_4XX")


def test_silent_4xx_match_and_trystar() -> None:
    match_code = (
        "def f(resp):\n"
        "    match resp.status_code:\n"
        "        case 404:\n"
        "            pass\n"
    )
    trystar_code = (
        "def f(resp):\n"
        "    try:\n"
        "        return 1\n"
        "    except* Exception:\n"
        "        if resp.status_code == 404:\n"
        "            pass\n"
    )
    assert _has_rule(match_code, "BAN_SILENT_4XX")
    assert _has_rule(trystar_code, "BAN_SILENT_4XX")


def test_allows_non_silent_4xx_cases() -> None:
    cases = [
        "def f(resp):\n    if resp.status_code > 499:\n        pass\n",
        "def f(resp):\n    if resp.status_code > 499 or resp.status_code is None:\n        pass\n",
        "def f(resp):\n    if resp.status_code == 404:\n        resp.raise_for_status()\n",
        "def f(resp):\n    if resp.status_code == 404:\n        logger.warning('missing')\n",
        "def f(resp):\n    if resp.status_code == 404:\n        return {'error': 'not found'}\n",
        "import urllib.error\n"
        "def f():\n"
        "    try:\n"
        "        return 1\n"
        "    except urllib.error.HTTPError as err:\n"
        "        match err.code:\n"
        "            case _:\n"
        "                raise\n",
    ]
    for code in cases:
        assert not _has_rule(code, "BAN_SILENT_4XX"), code


def test_assert_true_does_not_hide_swallow() -> None:
    code_4xx = (
        "import urllib.error\n"
        "def f():\n"
        "    try:\n"
        "        return 1\n"
        "    except urllib.error.HTTPError as err:\n"
        "        assert True\n"
        "        return None\n"
    )
    code_exc = (
        "def f():\n"
        "    try:\n"
        "        return 1\n"
        "    except Exception:\n"
        "        assert True\n"
        "        return None\n"
    )
    assert _has_rule(code_4xx, "BAN_SILENT_4XX")
    assert _has_rule(code_exc, "BAN_SILENT_EXCEPT")


def test_nested_4xx_narrowing_elif_and_unknown_operands() -> None:
    compliant = (
        "def f(resp):\n"
        "    if resp.status_code >= 400:\n"
        "        if resp.status_code < 500:\n"
        "            raise ValueError(1)\n"
        "        return None\n"
    )
    assert not _has_rule(compliant, "BAN_SILENT_4XX"), compliant
    elif_case = (
        "def f(resp):\n"
        "    if resp.status_code < 400:\n"
        "        logger.info('ok')\n"
        "    elif resp.status_code >= 500:\n"
        "        raise RuntimeError('5xx')\n"
        "    else:\n"
        "        pass\n"
    )
    assert _has_rule(elif_case, "BAN_SILENT_4XX")
    unknown_or = (
        "import urllib.error\n"
        "def f(err):\n"
        "    try:\n"
        "        return 1\n"
        "    except urllib.error.HTTPError as err:\n"
        "        if should_ignore(err) or err.code >= 500:\n"
        "            return None\n"
        "        raise\n"
    )
    assert _has_rule(unknown_or, "BAN_SILENT_4XX")
    unknown_limit = (
        "import urllib.error\n"
        "def f(err, limit):\n"
        "    try:\n"
        "        return 1\n"
        "    except urllib.error.HTTPError as err:\n"
        "        if 400 <= err.code < limit:\n"
        "            raise\n"
        "        return None\n"
    )
    assert _has_rule(unknown_limit, "BAN_SILENT_4XX")


def test_problematic_adversarial_constructs() -> None:
    handler_4xx = (
        "def run(resp):\n"
        "    if resp.status_code == 404:\n"
        "        resp.raise_for_status()\n"
    )
    assert not _has_rule(handler_4xx, "BAN_SILENT_4XX")
    negated = (
        "def f(resp):\n"
        "    if resp.status_code == 404:\n"
        "        return None\n"
    )
    assert _has_rule(negated, "BAN_SILENT_4XX")
    not_found_literal = (
        "from http import HTTPStatus\n"
        "def f(resp):\n"
        "    if resp.status_code in (HTTPStatus.NOT_FOUND, HTTPStatus.GONE):\n"
        "        pass\n"
    )
    assert _has_rule(not_found_literal, "BAN_SILENT_4XX")


def test_fix_hint_present_in_violations() -> None:
    exc_violations = arch_lint._check_silent_errors(
        "src/app.py",
        ast.parse("def f():\n    try:\n        return 1\n    except Exception:\n        pass\n"),
    )
    exc_items = [item for item in exc_violations if item.rule == "BAN_SILENT_EXCEPT"]
    assert exc_items
    exc_item = exc_items[0]
    assert exc_item.file == "src/app.py"
    assert exc_item.line == 4
    assert "4" in exc_item.fix_hint
    assert "raise" in exc_item.fix_hint

    http_violations = arch_lint._check_silent_errors(
        "src/app.py",
        ast.parse("def f(resp):\n    if resp.status_code == 404:\n        pass\n"),
    )
    assert http_violations
    http_item = http_violations[0]
    assert http_item.file == "src/app.py"
    assert http_item.line == 2
    assert http_item.rule == "BAN_SILENT_4XX"
    assert "2" in http_item.fix_hint
    assert "raise_for_status" in http_item.fix_hint
