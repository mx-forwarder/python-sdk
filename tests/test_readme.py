"""README samples must compile and import only names the package exports."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

import mx_forwarder

README = (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")
BLOCKS = re.findall(r"```python\n(.*?)```", README, re.S)


def test_readme_has_python_samples() -> None:
    assert len(BLOCKS) >= 5


@pytest.mark.parametrize("block", BLOCKS)
def test_sample_compiles_and_imports_exist(block: str) -> None:
    tree = ast.parse(block)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "mx_forwarder":
            for alias in node.names:
                assert hasattr(mx_forwarder, alias.name), alias.name
