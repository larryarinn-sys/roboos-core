"""
RoboOS AST Safety Sandbox
=========================
Validates user-edited and AI-generated Python scripts using AST inspection
before compilation, returns structured line/column diagnostics and detected
HAL API usage, and executes both module load and `run_step(robot, sensors)`
with strict step and wall-clock budgets.
"""

from __future__ import annotations

import ast
import math
import random
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple


ALLOWED_IMPORTS = {"math", "random"}

BLOCKED_MODULES = {
    "os",
    "sys",
    "subprocess",
    "shutil",
    "socket",
    "pathlib",
    "ctypes",
    "importlib",
    "builtins",
    "io",
    "pickle",
    "marshal",
    "threading",
    "multiprocessing",
    "asyncio",
    "urllib",
    "http",
    "requests",
    "httpx",
    "pty",
    "signal",
    "tempfile",
    "glob",
    "inspect",
    "traceback",
    "gc",
    "codecs",
    "platform",
    "webbrowser",
}

BLOCKED_CALLS = {
    "eval",
    "exec",
    "compile",
    "__import__",
    "open",
    "input",
    "breakpoint",
    "globals",
    "locals",
    "vars",
    "dir",
    "getattr",
    "setattr",
    "delattr",
    "hasattr",
    "memoryview",
    "type",
    "object",
    "exit",
    "quit",
    "format",
    "format_map",
    "pow",
    "super",
    "classmethod",
    "staticmethod",
    "property",
    "repr",
    "ascii",
}

BLOCKED_ATTRS = {"format", "format_map"}

MAX_COMPILE_STEPS = 2000
MAX_COMPILE_WALL_S = 0.050
MAX_EXECUTION_STEPS_PER_TICK = 12000
MAX_EXECUTION_WALL_S = 0.050
MAX_POW_EXPONENT = 12
MAX_POW_BITS = 4096
MAX_RANGE_ITEMS = 10000
MAX_MULT_CONST = 10**6
MAX_SEQ_MULTIPLY = 100_000


class SandboxSecurityError(Exception):
    """Raised when code violates AST or runtime safety rules."""


class SandboxTimeoutError(Exception):
    """Raised when module initialization or a tick exceeds step/wall-clock budget."""


@dataclass
class ValidationResult:
    valid: bool
    error: Optional[str] = None
    line: Optional[int] = None
    col: Optional[int] = None
    detected_apis: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


class _SafeMath:
    """Whitelisted math wrapper blocking C-level CPU DoS (VULN-5)."""

    _SAFE = {
        "sin",
        "cos",
        "tan",
        "asin",
        "acos",
        "atan",
        "atan2",
        "sqrt",
        "fabs",
        "floor",
        "ceil",
        "trunc",
        "degrees",
        "radians",
        "hypot",
        "log",
        "log2",
        "exp",
        "isnan",
        "isinf",
        "isfinite",
        "copysign",
        "fmod",
        "remainder",
        "pi",
        "e",
        "tau",
        "inf",
        "nan",
    }
    _DANGEROUS_ARGS = {
        "factorial": 1000,
        "comb": 1000,
        "perm": 1000,
        "lgamma": 10000,
        "gamma": 10000,
        "log10": 10000,
        "pow": MAX_POW_EXPONENT,
    }

    def __getattr__(self, name: str) -> Any:
        if name in self._SAFE:
            return getattr(math, name)
        if name in self._DANGEROUS_ARGS:
            if name == "pow":
                return _safe_pow
            limit = self._DANGEROUS_ARGS[name]

            def _bounded_math_fn(*args: Any) -> Any:
                for a in args:
                    if isinstance(a, bool):
                        raise SandboxSecurityError(
                            f"Boolean argument blocked in math.{name}()."
                        )
                    if isinstance(a, (int, float)):
                        if math.isnan(a) or math.isinf(a) or abs(a) > limit:
                            raise SandboxSecurityError(
                                f"math.{name}({a}) exceeds sandbox argument limit ({limit})."
                            )
                return getattr(math, name)(*args)

            return _bounded_math_fn
        raise SandboxSecurityError(
            f"math.{name} is not permitted in the RoboOS Sandbox."
        )


_SAFE_MATH = _SafeMath()


def _safe_import(
    name: str,
    globals_: Any = None,
    locals_: Any = None,
    fromlist: Any = (),
    level: int = 0,
) -> Any:
    if level != 0:
        raise SandboxSecurityError("Relative imports are blocked in the RoboOS Safety Sandbox.")
    root = name.split(".")[0]
    if root not in ALLOWED_IMPORTS:
        raise SandboxSecurityError(
            f"Import of '{name}' is blocked by the RoboOS Safety Sandbox."
        )
    for attr in (fromlist or ()):
        if not isinstance(attr, str) or attr == "*" or attr.startswith("_") or attr.endswith("__"):
            raise SandboxSecurityError(
                f"Import of private/dunder name '{attr}' is blocked by the RoboOS Safety Sandbox."
            )
    if root == "math":
        return _SAFE_MATH
    return __import__(name, globals_, locals_, fromlist, level)


def _safe_range(*args: Any) -> range:
    r = range(*args)
    if len(r) > MAX_RANGE_ITEMS:
        raise SandboxSecurityError(
            f"Range size ({len(r)}) exceeds sandbox limit ({MAX_RANGE_ITEMS})."
        )
    return r


def _safe_pow(base: Any, exp: Any) -> Any:
    if isinstance(exp, bool) or isinstance(base, bool):
        raise SandboxSecurityError("Boolean exponentiation is blocked in sandbox.")
    if isinstance(exp, (int, float)):
        if math.isnan(exp) or math.isinf(exp) or abs(exp) > MAX_POW_EXPONENT:
            raise SandboxSecurityError(
                f"Exponent {exp} exceeds sandbox limit ({MAX_POW_EXPONENT})."
            )
    else:
        raise SandboxSecurityError("Non-numeric exponentiation is blocked in sandbox.")

    if isinstance(base, int) and isinstance(exp, int) and exp > 0:
        if base.bit_length() * exp > MAX_POW_BITS:
            raise SandboxSecurityError(
                f"Integer power exceeds sandbox bit-length limit ({MAX_POW_BITS} bits)."
            )
    return base ** exp


def _safe_mul(left: Any, right: Any) -> Any:
    if isinstance(left, (str, bytes, bytearray, list, tuple)) and isinstance(right, int) and not isinstance(right, bool):
        if right > 0 and len(left) * right > MAX_SEQ_MULTIPLY:
            raise SandboxSecurityError(
                f"Sequence multiplication ({len(left)} * {right}) exceeds sandbox limit ({MAX_SEQ_MULTIPLY})."
            )
    elif isinstance(right, (str, bytes, bytearray, list, tuple)) and isinstance(left, int) and not isinstance(left, bool):
        if left > 0 and len(right) * left > MAX_SEQ_MULTIPLY:
            raise SandboxSecurityError(
                f"Sequence multiplication ({left} * {len(right)}) exceeds sandbox limit ({MAX_SEQ_MULTIPLY})."
            )
    return left * right


def _extract_const_number(node: ast.AST, _depth: int = 0) -> Optional[float]:
    if _depth > 12:
        return None
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return float(node.value)
        return None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        inner = _extract_const_number(node.operand, _depth + 1)
        if inner is None:
            return None
        return -inner if isinstance(node.op, ast.USub) else inner
    if isinstance(node, ast.BinOp):
        left = _extract_const_number(node.left, _depth + 1)
        right = _extract_const_number(node.right, _depth + 1)
        if left is None or right is None:
            return None
        if math.isnan(left) or math.isnan(right) or math.isinf(left) or math.isinf(right):
            return float("inf")
        try:
            if isinstance(node.op, ast.Add):
                return float(left + right)
            if isinstance(node.op, ast.Sub):
                return float(left - right)
            if isinstance(node.op, ast.Mult):
                return float(left * right)
            if isinstance(node.op, ast.Div):
                return float("inf") if right == 0 else float(left / right)
            if isinstance(node.op, ast.FloorDiv):
                return float("inf") if right == 0 else float(left // right)
            if isinstance(node.op, ast.Mod):
                return float("inf") if right == 0 else float(left % right)
            if isinstance(node.op, ast.Pow):
                if abs(right) > 100 or (abs(left) > 10 and abs(right) > 12):
                    return float("inf")
                return float(left ** right)
        except (OverflowError, ZeroDivisionError, ValueError):
            return float("inf")
    return None


def _contains_pow(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, (ast.BinOp, ast.AugAssign)) and isinstance(sub.op, ast.Pow):
            return True
    return False


def _is_seq_literal(node: ast.AST) -> bool:
    return (
        isinstance(node, (ast.List, ast.Tuple))
        or (isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)))
    )


class _SafeOpTransformer(ast.NodeTransformer):
    """Rewrite `a ** b` and `a * b` to runtime-bounded helpers."""

    def visit_BinOp(self, node: ast.BinOp) -> ast.AST:
        self.generic_visit(node)
        if isinstance(node.op, ast.Pow):
            return ast.copy_location(
                ast.Call(
                    func=ast.Name(id="_roboos_pow", ctx=ast.Load()),
                    args=[node.left, node.right],
                    keywords=[],
                ),
                node,
            )
        if isinstance(node.op, ast.Mult):
            if (
                (isinstance(node.left, ast.Constant) and isinstance(node.left.value, float))
                or (isinstance(node.right, ast.Constant) and isinstance(node.right.value, float))
            ):
                return node
            return ast.copy_location(
                ast.Call(
                    func=ast.Name(id="_roboos_mul", ctx=ast.Load()),
                    args=[node.left, node.right],
                    keywords=[],
                ),
                node,
            )
        return node

    def visit_AugAssign(self, node: ast.AugAssign) -> ast.AST:
        self.generic_visit(node)
        if isinstance(node.op, ast.Pow):
            if isinstance(node.target, ast.Name):
                load_target = ast.Name(id=node.target.id, ctx=ast.Load())
            elif isinstance(node.target, ast.Attribute):
                load_target = ast.Attribute(
                    value=node.target.value, attr=node.target.attr, ctx=ast.Load()
                )
            else:
                return node
            call = ast.Call(
                func=ast.Name(id="_roboos_pow", ctx=ast.Load()),
                args=[load_target, node.value],
                keywords=[],
            )
            return ast.copy_location(
                ast.Assign(targets=[node.target], value=call),
                node,
            )
        if isinstance(node.op, ast.Mult) and isinstance(node.target, ast.Name):
            load_target = ast.Name(id=node.target.id, ctx=ast.Load())
            call = ast.Call(
                func=ast.Name(id="_roboos_mul", ctx=ast.Load()),
                args=[load_target, node.value],
                keywords=[],
            )
            return ast.copy_location(
                ast.Assign(targets=[node.target], value=call),
                node,
            )
        return node


_SafePowTransformer = _SafeOpTransformer


def validate_ast(code: str) -> ValidationResult:
    """Parse and inspect Python AST for unsafe imports, calls, private attributes, or bombs."""
    if not code or not code.strip():
        return ValidationResult(valid=False, error="Script is empty.", line=1, col=1)

    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        return ValidationResult(
            valid=False,
            error=f"SyntaxError at line {exc.lineno}, col {exc.offset}: {exc.msg}",
            line=exc.lineno,
            col=exc.offset,
        )

    detected_apis: set[str] = set()

    # Check top-level `def run_step(robot, sensors):`
    top_level_run_steps = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "run_step"
    ]
    if not top_level_run_steps:
        return ValidationResult(
            valid=False,
            error="Missing Entrypoint: Script must define top-level 'def run_step(robot, sensors):'.",
            line=1,
            col=1,
        )

    entry_fn = top_level_run_steps[-1]
    arg_count = len(entry_fn.args.args) + len(entry_fn.args.posonlyargs)
    if arg_count < 2 and entry_fn.args.vararg is None:
        return ValidationResult(
            valid=False,
            error=f"Signature Error (line {entry_fn.lineno}): 'run_step(robot, sensors)' must accept 2 arguments.",
            line=entry_fn.lineno,
            col=entry_fn.col_offset + 1,
        )

    for node in ast.walk(tree):
        # 1. Block classes and async constructs
        if isinstance(node, (ast.ClassDef, ast.AsyncFunctionDef, ast.AsyncFor, ast.AsyncWith, ast.Await)):
            return ValidationResult(
                valid=False,
                error=f"Security Violation (line {node.lineno}): '{type(node).__name__}' is blocked by RoboOS Safety Sandbox.",
                line=node.lineno,
                col=node.col_offset + 1,
            )

        # 2. Inspect imports
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in BLOCKED_MODULES or root not in ALLOWED_IMPORTS:
                    return ValidationResult(
                        valid=False,
                        error=f"Security Violation (line {node.lineno}): 'import {alias.name}' is blocked by RoboOS Safety Sandbox (only math/random allowed).",
                        line=node.lineno,
                        col=node.col_offset + 1,
                    )
                if alias.asname and (alias.asname.startswith("_") or alias.asname.endswith("__")):
                    return ValidationResult(
                        valid=False,
                        error=f"Security Violation (line {node.lineno}): Private/dunder import alias '{alias.asname}' is blocked.",
                        line=node.lineno,
                        col=node.col_offset + 1,
                    )

        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            root = mod.split(".")[0]
            if node.level != 0 or root in BLOCKED_MODULES or root not in ALLOWED_IMPORTS:
                return ValidationResult(
                    valid=False,
                    error=f"Security Violation (line {node.lineno}): 'from {mod} import ...' is blocked by RoboOS Safety Sandbox.",
                    line=node.lineno,
                    col=node.col_offset + 1,
                )
            for alias in node.names:
                imported = alias.name
                if imported == "*" or imported.startswith("_") or imported.endswith("__"):
                    return ValidationResult(
                        valid=False,
                        error=f"Security Violation (line {node.lineno}): Cannot import private/dunder name '{imported}'.",
                        line=node.lineno,
                        col=node.col_offset + 1,
                    )
                if alias.asname and (alias.asname.startswith("_") or alias.asname.endswith("__")):
                    return ValidationResult(
                        valid=False,
                        error=f"Security Violation (line {node.lineno}): Private/dunder import alias '{alias.asname}' is blocked.",
                        line=node.lineno,
                        col=node.col_offset + 1,
                    )

        # 3. Block dangerous builtin calls
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in BLOCKED_CALLS:
                return ValidationResult(
                    valid=False,
                    error=f"Security Violation (line {node.lineno}): Call to '{node.func.id}()' is blocked by RoboOS Safety Sandbox.",
                    line=node.lineno,
                    col=node.col_offset + 1,
                )

        # 4. Block all leading-underscore / dunder / format attribute access & record HAL calls
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("_") or node.attr.endswith("__"):
                return ValidationResult(
                    valid=False,
                    error=f"Security Violation (line {node.lineno}): Access to private/dunder attribute '{node.attr}' is blocked.",
                    line=node.lineno,
                    col=node.col_offset + 1,
                )
            if node.attr in BLOCKED_ATTRS:
                return ValidationResult(
                    valid=False,
                    error=f"Security Violation (line {node.lineno}): Call to '.{node.attr}()' is blocked by RoboOS Safety Sandbox.",
                    line=node.lineno,
                    col=node.col_offset + 1,
                )
            if isinstance(node.value, ast.Name) and node.value.id in ("robot", "sensors"):
                detected_apis.add(f"{node.value.id}.{node.attr}")

        # 5. Block all leading-underscore / dunder identifiers (VULN-7)
        elif isinstance(node, ast.Name):
            if node.id.startswith("_"):
                return ValidationResult(
                    valid=False,
                    error=f"Security Violation (line {node.lineno}): Reference to private/underscore identifier '{node.id}' is blocked.",
                    line=node.lineno,
                    col=node.col_offset + 1,
                )

        elif isinstance(node, ast.FunctionDef) and node.name != "run_step" and node.name.startswith("_"):
            return ValidationResult(
                valid=False,
                error=f"Security Violation (line {node.lineno}): Private function name '{node.name}' is blocked.",
                line=node.lineno,
                col=node.col_offset + 1,
            )

        elif isinstance(node, ast.arg) and node.arg.startswith("_"):
            return ValidationResult(
                valid=False,
                error=f"Security Violation (line {node.lineno}): Private parameter name '{node.arg}' is blocked.",
                line=node.lineno,
                col=node.col_offset + 1,
            )

        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            for nm in node.names:
                if nm.startswith("_"):
                    return ValidationResult(
                        valid=False,
                        error=f"Security Violation (line {node.lineno}): Private global/nonlocal '{nm}' is blocked.",
                        line=node.lineno,
                        col=node.col_offset + 1,
                    )

        # 6. Block exponentiation & memory-bomb multiplications (BUG-02, VULN-6, VULN-10)
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow):
            if _contains_pow(node.right):
                return ValidationResult(
                    valid=False,
                    error=f"Security Violation (line {node.lineno}): Nested exponentiation is blocked by RoboOS Safety Sandbox.",
                    line=node.lineno,
                    col=node.col_offset + 1,
                )
            exp_val = _extract_const_number(node.right)
            if exp_val is not None:
                if math.isnan(exp_val) or math.isinf(exp_val) or abs(exp_val) > MAX_POW_EXPONENT:
                    return ValidationResult(
                        valid=False,
                        error=f"Security Violation (line {node.lineno}): Exponent {exp_val} exceeds sandbox limit ({MAX_POW_EXPONENT}).",
                        line=node.lineno,
                        col=node.col_offset + 1,
                    )
                base_val = _extract_const_number(node.left)
                if base_val is not None and abs(base_val) > 1000 and exp_val > 3:
                    return ValidationResult(
                        valid=False,
                        error=f"Security Violation (line {node.lineno}): Large power expression is blocked by RoboOS Safety Sandbox.",
                        line=node.lineno,
                        col=node.col_offset + 1,
                    )

        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
            has_seq = _is_seq_literal(node.left) or _is_seq_literal(node.right)
            cap = MAX_SEQ_MULTIPLY if has_seq else MAX_MULT_CONST
            for operand in (node.left, node.right):
                v = _extract_const_number(operand)
                if v is not None and (math.isnan(v) or math.isinf(v) or abs(v) > cap):
                    return ValidationResult(
                        valid=False,
                        error=f"Security Violation (line {node.lineno}): Large multiplication constant ({v}) is blocked.",
                        line=node.lineno,
                        col=node.col_offset + 1,
                    )

        elif isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Mult):
            v = _extract_const_number(node.value)
            if v is not None and (math.isnan(v) or math.isinf(v) or abs(v) > MAX_MULT_CONST):
                return ValidationResult(
                    valid=False,
                    error=f"Security Violation (line {node.lineno}): Large augmented multiplication ({v}) is blocked.",
                    line=node.lineno,
                    col=node.col_offset + 1,
                )

        elif isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Pow):
            return ValidationResult(
                valid=False,
                error=f"Security Violation (line {node.lineno}): Augmented power assignment '**=' is blocked. Use 'x = x ** e'.",
                line=node.lineno,
                col=node.col_offset + 1,
            )

    warnings: List[str] = []
    api_list = sorted(detected_apis)
    if not any(a.startswith("robot.") for a in api_list):
        warnings.append("Script reads sensors or runs logic without calling any robot.* actuator.")

    return ValidationResult(
        valid=True,
        error=None,
        detected_apis=api_list,
        warnings=warnings,
    )


def compile_sandboxed_script(
    code: str, log_callback: Optional[Callable[[str], None]] = None
) -> Tuple[Optional[Callable[..., Any]], ValidationResult]:
    """
    Validate and compile `code` into an isolated callable `run_step(robot, sensors)`.
    Module-level initialization is traced with step and wall-clock limits.
    Returns `(callable, ValidationResult)`.
    """
    validation = validate_ast(code)
    if not validation.valid:
        return None, validation

    def _sandbox_print(*args: Any, **kwargs: Any) -> None:
        sep = kwargs.get("sep", " ")
        msg = sep.join(str(a) for a in args)
        if log_callback:
            log_callback(msg)

    safe_builtins: Dict[str, Any] = {
        "abs": abs,
        "min": min,
        "max": max,
        "round": round,
        "len": len,
        "range": _safe_range,
        "enumerate": enumerate,
        "int": int,
        "float": float,
        "str": str,
        "bool": bool,
        "list": list,
        "dict": dict,
        "tuple": tuple,
        "set": set,
        "sum": sum,
        "any": any,
        "all": all,
        "sorted": sorted,
        "zip": zip,
        "True": True,
        "False": False,
        "None": None,
        "print": _sandbox_print,
        "__import__": _safe_import,
    }

    namespace: Dict[str, Any] = {
        "__builtins__": safe_builtins,
        "_roboos_pow": _safe_pow,
        "_roboos_mul": _safe_mul,
        "math": _SAFE_MATH,
        "random": random,
    }

    try:
        tree = ast.parse(code, mode="exec")
        tree = _SafeOpTransformer().visit(tree)
        ast.fix_missing_locations(tree)
        compiled = compile(tree, "<roboos_script>", "exec")
    except Exception as exc:
        return None, ValidationResult(
            valid=False,
            error=f"Compile Error: {type(exc).__name__}: {exc}",
        )

    steps = 0
    script_time = 0.0
    active_start: Optional[float] = None

    def _compile_tracer(frame: Any, event: str, arg: Any) -> Any:
        nonlocal steps, script_time, active_start
        now = time.perf_counter()
        if frame.f_code.co_filename != "<roboos_script>":
            if active_start is not None:
                script_time += now - active_start
                active_start = None
            return None

        if active_start is None:
            active_start = now
        else:
            script_time += now - active_start
            active_start = now

        if event == "line":
            steps += 1
            if steps > MAX_COMPILE_STEPS:
                raise SandboxTimeoutError(
                    f"Compile/Load aborted: module initialization exceeded budget ({MAX_COMPILE_STEPS} steps)."
                )
        if script_time > MAX_COMPILE_WALL_S:
            raise SandboxTimeoutError(
                f"Compile/Load aborted: module initialization exceeded {MAX_COMPILE_WALL_S*1000:.0f}ms wall-clock budget."
            )
        return _compile_tracer

    prev_trace = sys.gettrace()
    sys.settrace(_compile_tracer)
    try:
        exec(compiled, namespace, namespace)
    except Exception as exc:
        return None, ValidationResult(
            valid=False,
            error=f"Compile/Load Error: {type(exc).__name__}: {exc}",
        )
    finally:
        sys.settrace(prev_trace)

    fn = namespace.get("run_step")
    if not callable(fn):
        return None, ValidationResult(
            valid=False,
            error="Missing Entrypoint: 'run_step' is not callable.",
        )

    return fn, validation


def execute_sandboxed_step(fn: Callable[..., Any], robot: Any, sensors: Any) -> None:
    """
    Execute one simulation tick of `run_step(robot, sensors)` with an instruction
    and wall-clock budget to guard against infinite loops or CPU bombs.
    """
    steps = 0
    script_time = 0.0
    active_start: Optional[float] = None

    def _tracer(frame: Any, event: str, arg: Any) -> Any:
        nonlocal steps, script_time, active_start
        now = time.perf_counter()
        if frame.f_code.co_filename != "<roboos_script>":
            if active_start is not None:
                script_time += now - active_start
                active_start = None
            return None

        if active_start is None:
            active_start = now
        else:
            script_time += now - active_start
            active_start = now

        if event == "line":
            steps += 1
            if steps > MAX_EXECUTION_STEPS_PER_TICK:
                raise SandboxTimeoutError(
                    f"Execution aborted: tick exceeded {MAX_EXECUTION_STEPS_PER_TICK} steps (possible infinite loop)."
                )
        if script_time > MAX_EXECUTION_WALL_S:
            raise SandboxTimeoutError(
                f"Execution aborted: tick exceeded {MAX_EXECUTION_WALL_S * 1000:.0f}ms wall-clock budget (possible infinite loop)."
            )
        return _tracer

    prev_trace = sys.gettrace()
    sys.settrace(_tracer)
    try:
        fn(robot, sensors)
    finally:
        sys.settrace(prev_trace)
