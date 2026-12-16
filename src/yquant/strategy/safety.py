# yquant/strategy/safety.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Deterministic AST safety and static anti-lookahead verifier for strategy code."""

from __future__ import annotations

import ast
from typing import Any, Dict, List, Optional, Set, Type

from pydantic import BaseModel, Field

from yquant.core.exceptions import StrategySafetyError
from yquant.strategy.base import Strategy

ALLOWED_IMPORT_PREFIXES: Set[str] = {
    "__future__",
    "math",
    "statistics",
    "datetime",
    "typing",
    "collections",
    "dataclasses",
    "enum",
    "numpy",
    "pandas",
    "pydantic",
    "yquant",
}

FORBIDDEN_CALLS: Set[str] = {
    "exec",
    "eval",
    "compile",
    "__import__",
    "open",
    "input",
    "breakpoint",
    "globals",
    "locals",
    "vars",
    "getattr",
    "setattr",
    "delattr",
}

FORBIDDEN_ATTRIBUTES: Set[str] = {
    "__subclasses__",
    "__bases__",
    "__mro__",
    "__globals__",
    "__builtins__",
    "__code__",
    "__class__",
    "__dict__",
    "_panel",
    "_dfs",
    "_bars_by_asset",
    "_bars_by_date",
    "_filings_by_asset",
}


class SafetyViolation(BaseModel):
    """Single safety or static look-ahead violation detected in strategy source code."""

    code: str
    line: int
    message: str


class SafetyReport(BaseModel):
    """Structured output returned by :class:`ASTSafetyGate`."""

    is_safe: bool
    errors: List[SafetyViolation] = Field(default_factory=list)
    warnings: List[SafetyViolation] = Field(default_factory=list)
    strategy_classes: List[str] = Field(default_factory=list)


def _is_allowed_module(module_name: str) -> bool:
    top = module_name.split(".")[0]
    if top not in ALLOWED_IMPORT_PREFIXES:
        return False
    # Block reaching into execution/storage internals from inside strategy code.
    if module_name.startswith(
        ("yquant.execution", "yquant.core.storage", "yquant.interfaces")
    ):
        return False
    return True


def _is_negative_constant(node: ast.AST) -> bool:
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        if isinstance(node.operand, ast.Constant) and isinstance(node.operand.value, (int, float)):
            return node.operand.value > 0
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value < 0
    return False


class ASTSafetyGate:
    """Validates AI-generated or untrusted Python strategy code before execution."""

    def validate(
        self,
        source_code: str,
        *,
        dry_instantiate: bool = True,
    ) -> SafetyReport:
        """Run syntax, import-whitelist, reflection, and static anti-lookahead checks."""
        errors: List[SafetyViolation] = []
        warnings: List[SafetyViolation] = []

        try:
            tree = ast.parse(source_code)
        except SyntaxError as exc:
            return SafetyReport(
                is_safe=False,
                errors=[
                    SafetyViolation(
                        code="SYNTAX_ERROR",
                        line=exc.lineno or 0,
                        message=f"Python syntax error: {exc.msg}",
                    )
                ],
            )

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if not _is_allowed_module(alias.name):
                        errors.append(
                            SafetyViolation(
                                code="FORBIDDEN_IMPORT",
                                line=node.lineno,
                                message=f"Import '{alias.name}' is not in the strategy whitelist.",
                            )
                        )
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if node.level > 0 or not _is_allowed_module(mod):
                    errors.append(
                        SafetyViolation(
                            code="FORBIDDEN_IMPORT",
                            line=node.lineno,
                            message=f"Import from '{mod}' is not permitted inside strategy code.",
                        )
                    )
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
                    errors.append(
                        SafetyViolation(
                            code="FORBIDDEN_CALL",
                            line=node.lineno,
                            message=f"Builtin call '{node.func.id}()' is blocked for sandbox safety.",
                        )
                    )
                # Static anti-lookahead check: .shift(-k) pulls future rows backward.
                if isinstance(node.func, ast.Attribute) and node.func.attr == "shift":
                    args_to_check = list(node.args[:1]) + [
                        kw.value for kw in node.keywords if kw.arg == "periods"
                    ]
                    if any(_is_negative_constant(arg) for arg in args_to_check):
                        errors.append(
                            SafetyViolation(
                                code="STATIC_LOOKAHEAD_SHIFT",
                                line=node.lineno,
                                message=(
                                    "Negative .shift(-k) detected: shifting backward leaks future "
                                    "bar data into current signals."
                                ),
                            )
                        )
            elif isinstance(node, ast.Attribute):
                if node.attr in FORBIDDEN_ATTRIBUTES:
                    errors.append(
                        SafetyViolation(
                            code="FORBIDDEN_ATTRIBUTE",
                            line=node.lineno,
                            message=f"Accessing '{node.attr}' is prohibited in strategy code.",
                        )
                    )

        if errors:
            return SafetyReport(is_safe=False, errors=errors, warnings=warnings)

        # Dry-load into a fresh namespace to verify Strategy subclass presence.
        strategy_classes: List[str] = []
        if dry_instantiate:
            try:
                loaded = self._exec_in_sandbox(source_code)
                for cls_name, cls_obj in loaded.items():
                    cls_obj()  # Confirm zero-arg default instantiation works cleanly.
                    strategy_classes.append(cls_name)
            except Exception as exc:
                errors.append(
                    SafetyViolation(
                        code="LOAD_OR_INIT_ERROR",
                        line=0,
                        message=f"Strategy failed sandbox dry-load/init: {type(exc).__name__}: {exc}",
                    )
                )
                return SafetyReport(is_safe=False, errors=errors, warnings=warnings)

            if not strategy_classes:
                errors.append(
                    SafetyViolation(
                        code="NO_STRATEGY_SUBCLASS",
                        line=0,
                        message="No concrete yquant.Strategy subclass found in source code.",
                    )
                )
                return SafetyReport(is_safe=False, errors=errors, warnings=warnings)

        return SafetyReport(
            is_safe=True,
            errors=[],
            warnings=warnings,
            strategy_classes=sorted(strategy_classes),
        )

    def load_strategy_class(
        self,
        source_code: str,
        class_name: Optional[str] = None,
    ) -> Type[Strategy]:
        """Validate *source_code* and return the concrete :class:`Strategy` subclass.

        Raises:
            StrategySafetyError: If validation fails or no matching class exists.
        """
        report = self.validate(source_code, dry_instantiate=True)
        if not report.is_safe:
            details = "; ".join(f"[L{e.line} {e.code}] {e.message}" for e in report.errors)
            raise StrategySafetyError(f"Strategy safety gate rejected code: {details}")

        classes = self._exec_in_sandbox(source_code)
        if class_name:
            if class_name not in classes:
                raise StrategySafetyError(
                    f"Strategy class '{class_name}' not found. Available: {sorted(classes.keys())}"
                )
            return classes[class_name]
        # Deterministically select the first sorted class when class_name is omitted.
        first_name = sorted(classes.keys())[0]
        return classes[first_name]

    @staticmethod
    def _exec_in_sandbox(source_code: str) -> Dict[str, Type[Strategy]]:
        safe_builtins: Dict[str, Any] = {
            "__build_class__": __build_class__,
            "__import__": __import__,
            "abs": abs,
            "all": all,
            "any": any,
            "bool": bool,
            "dict": dict,
            "enumerate": enumerate,
            "filter": filter,
            "float": float,
            "int": int,
            "isinstance": isinstance,
            "issubclass": issubclass,
            "len": len,
            "list": list,
            "map": map,
            "max": max,
            "min": min,
            "object": object,
            "pow": pow,
            "range": range,
            "reversed": reversed,
            "round": round,
            "set": set,
            "sorted": sorted,
            "str": str,
            "sum": sum,
            "super": super,
            "tuple": tuple,
            "zip": zip,
            "ValueError": ValueError,
            "TypeError": TypeError,
            "KeyError": KeyError,
            "IndexError": IndexError,
            "Exception": Exception,
        }
        namespace: Dict[str, Any] = {"__builtins__": safe_builtins, "__name__": "yquant_user_strategy"}
        exec(compile(source_code, "<yquant_strategy>", "exec"), namespace)
        found: Dict[str, Type[Strategy]] = {}
        for name, obj in namespace.items():
            if (
                isinstance(obj, type)
                and issubclass(obj, Strategy)
                and obj is not Strategy
                and not getattr(obj, "__abstractmethods__", None)
            ):
                found[name] = obj
        return found
