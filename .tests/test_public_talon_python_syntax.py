"""Browser address lookups must parse on the public Talon release's Python 3.11.

The public Talon 0.4.0 runs Python 3.11.4. Upstream's move to Python 3.14 style
rewrote `except (ui.UIErr, AttributeError):` as `except ui.UIErr, AttributeError:`,
and Talon then logged "SyntaxError: multiple exception types must be
parenthesized" and skipped both modules on every boot.
"""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(
    "rel", ["tags/browser/browser_mac.py", "apps/safari/safari.py"]
)
def test_address_lookup_parses_on_python_311_and_catches_both_errors(rel):
    tree = ast.parse((ROOT / rel).read_text(), filename=rel, feature_version=(3, 11))
    caught = [
        ast.unparse(node.type)
        for node in ast.walk(tree)
        if isinstance(node, ast.ExceptHandler) and node.type is not None
    ]
    assert "(ui.UIErr, AttributeError)" in caught
