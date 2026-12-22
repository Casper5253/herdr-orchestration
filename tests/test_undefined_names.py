"""Every global name used in hx exists.

`hx alias` shipped with `host.detect()` and no `host` import (22 Dec 2026):
thousands of tests passed because none ran the command itself.
"""
from __future__ import annotations

import builtins
import symtable
from pathlib import Path

import pytest

HX = Path(__file__).resolve().parents[1] / "hx"
KNOWN = set(dir(builtins)) | {"__file__", "__path__"}


def undefined_names(source: str, filename: str = "x.py") -> list[str]:
    table = symtable.symtable(source, filename, "exec")
    scopes = [table]
    for scope in scopes:
        scopes.extend(scope.get_children())
    defined = KNOWN | {s.get_name() for s in table.get_symbols()
                       if s.is_assigned() or s.is_imported() or s.is_namespace()}
    defined |= {s.get_name() for scope in scopes for s in scope.get_symbols()
                if s.is_declared_global() and s.is_assigned()}
    return sorted({f"{scope.get_name()}: {s.get_name()}"
                   for scope in scopes for s in scope.get_symbols()
                   if s.is_global() and s.is_referenced() and s.get_name() not in defined})


@pytest.mark.parametrize("path", sorted(HX.rglob("*.py")), ids=lambda p: p.relative_to(HX).as_posix())
def test_every_global_name_exists(path):
    assert undefined_names(path.read_text(encoding="utf-8-sig"), str(path)) == []


def test_it_catches_the_missing_import():
    assert undefined_names("def _alias():\n    return host.detect()\n") == ["_alias: host"]
