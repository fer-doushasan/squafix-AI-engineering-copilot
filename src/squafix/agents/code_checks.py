"""Static checks on AI-generated Python test code. The code is parsed, NEVER executed."""

import ast

from pydantic import BaseModel

# Imports that let a test reach outside its sandbox (processes, network, deletion).
RISKY_MODULES: dict[str, str] = {
    "subprocess": "runs external processes",
    "socket": "opens network connections",
    "requests": "makes network calls",
    "httpx": "makes network calls",
    "httpx2": "makes network calls",
    "urllib": "makes network calls",
    "aiohttp": "makes network calls",
    "ctypes": "calls native code",
    "multiprocessing": "spawns processes",
}

# Calls (by dotted name or bare name) that are dangerous in a test.
RISKY_CALLS: dict[str, str] = {
    "eval": "executes arbitrary code",
    "exec": "executes arbitrary code",
    "compile": "compiles arbitrary code",
    "__import__": "dynamic import",
    "os.system": "runs a shell command",
    "os.popen": "runs a shell command",
    "os.remove": "deletes files",
    "os.unlink": "deletes files",
    "os.rmdir": "deletes directories",
    "shutil.rmtree": "deletes directory trees",
    "shutil.move": "moves files",
}

WRITE_MODES = ("w", "a", "x", "+")


class CodeCheckResult(BaseModel):
    syntax_ok: bool
    syntax_error: str | None = None
    test_count: int = 0
    warnings: list[str] = []


def check_test_code(source: str) -> CodeCheckResult:
    """Parse `source` and report problems a human reviewer should look at."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return CodeCheckResult(syntax_ok=False, syntax_error=f"line {exc.lineno}: {exc.msg}")

    warnings: list[str] = []
    test_count = 0

    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith("test_"):
            test_count += 1

        elif isinstance(node, ast.Import):
            for alias in node.names:
                _check_module(alias.name, node.lineno, warnings)

        elif isinstance(node, ast.ImportFrom) and node.module:
            _check_module(node.module, node.lineno, warnings)

        elif isinstance(node, ast.Call):
            name = _call_name(node.func)
            if name in RISKY_CALLS:
                warnings.append(f"line {node.lineno}: `{name}()` {RISKY_CALLS[name]}")
            elif name == "open" and _opens_for_writing(node):
                warnings.append(
                    f"line {node.lineno}: `open()` in write mode — make sure it writes only under tmp_path"
                )

    if test_count == 0:
        warnings.append("no `test_` functions found — pytest would collect nothing")

    return CodeCheckResult(syntax_ok=True, test_count=test_count, warnings=warnings)


def _check_module(module: str, lineno: int, warnings: list[str]) -> None:
    root = module.split(".")[0]
    if root in RISKY_MODULES:
        warnings.append(f"line {lineno}: imports `{module}` ({RISKY_MODULES[root]})")


def _call_name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return f"{func.value.id}.{func.attr}"
    return None


def _opens_for_writing(call: ast.Call) -> bool:
    mode: ast.expr | None = call.args[1] if len(call.args) > 1 else None
    for keyword in call.keywords:
        if keyword.arg == "mode":
            mode = keyword.value
    return isinstance(mode, ast.Constant) and isinstance(mode.value, str) and any(m in mode.value for m in WRITE_MODES)
