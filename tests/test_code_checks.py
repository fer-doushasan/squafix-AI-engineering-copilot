"""Static checker for generated test code (parse only, never execute)."""

import pytest

from squafix.agents import check_test_code

SAFE = """
import pytest
from app.calc import add

def test_add():
    assert add(1, 2) == 3

def test_writes_only_tmp(tmp_path):
    (tmp_path / "x.txt").write_text("ok")
"""


def test_safe_code_has_no_warnings():
    result = check_test_code(SAFE)
    assert result.syntax_ok
    assert result.test_count == 2
    assert result.warnings == []


def test_syntax_error_reported_with_line():
    result = check_test_code("def test_x(:\n    pass\n")
    assert not result.syntax_ok
    assert result.syntax_error.startswith("line 1")


def test_no_tests_is_warned():
    result = check_test_code("x = 1\n")
    assert result.test_count == 0
    assert any("no `test_` functions" in w for w in result.warnings)


@pytest.mark.parametrize(
    ("snippet", "expected"),
    [
        ("import subprocess", "subprocess"),
        ("from subprocess import run", "subprocess"),
        ("import requests", "network"),
        ("import urllib.request", "network"),
        ("import os\nos.system('rm -rf /')", "os.system"),
        ("import shutil\nshutil.rmtree('/home')", "shutil.rmtree"),
        ("eval('1+1')", "eval"),
        ("exec('x=1')", "exec"),
        ("open('/etc/passwd', 'w')", "write mode"),
        ("open('out.txt', mode='a')", "write mode"),
    ],
)
def test_risky_code_is_flagged(snippet: str, expected: str):
    result = check_test_code(snippet + "\n\ndef test_x():\n    assert True\n")
    assert result.syntax_ok
    assert any(expected in w for w in result.warnings), result.warnings


def test_open_for_reading_is_fine():
    result = check_test_code("def test_x():\n    open('data.txt').read()\n")
    assert result.warnings == []


def test_code_is_never_executed(tmp_path):
    marker = tmp_path / "executed"
    check_test_code(f"open({str(marker)!r}, 'w').write('boom')\n\ndef test_x():\n    pass\n")
    assert not marker.exists()
