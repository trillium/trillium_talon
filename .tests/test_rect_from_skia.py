"""Rect and Point2d come from the top-level skia module, never from talon.ui.

Source: Talon warns "from talon.ui import Rect is deprecated, use `from skia import
Rect`" at every start for each such import, which hides the warnings that mean something.
"""

import ast
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _is_test(path):
    return path.parts[0] in (".tests", "test") or path.name.startswith("test_")


def test_no_plugin_file_imports_rect_or_point2d_from_talon_ui():
    tracked = subprocess.run(
        ["git", "ls-files", "-z", "*.py"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split("\0")
    plugin_files = [name for name in tracked if name and not _is_test(Path(name))]
    assert plugin_files

    deprecated = []
    for name in plugin_files:
        source = (REPO / name).read_text(encoding="utf-8")
        if "talon.ui" not in source:
            continue
        deprecated += [
            f"{name}:{node.lineno}"
            for node in ast.walk(ast.parse(source, filename=name))
            if isinstance(node, ast.ImportFrom)
            and node.module == "talon.ui"
            and any(alias.name in ("Rect", "Point2d") for alias in node.names)
        ]
    assert deprecated == [], "import these from skia instead"
