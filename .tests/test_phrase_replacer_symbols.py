"""Symbol rows of phrase_replacements.csv work by voice, in commands and dictation.

Intent: the phrase replacer's own docstring ("christa mark" -> "?" everywhere). The rows
stopped working when the symbols moved to settings/symbols.csv: each boot logged
"[phrase_replacer] Symbol injection failed" and neither list held them.
"""

import importlib.util
import io
import sys

import pytest
import talon

from trillium.core.phrase_replacer import phrase_replacer

# Rows of the shipped phrase_replacements.csv, copied so that editing that file, which
# the user does by hand, cannot fail these tests.
REPLACEMENTS_CSV = """\
# Symbols — these become recognized spoken forms for the character
Type,Replacement,Original
symbol,?,christa mark
symbol,?,quest mark
"""
SYMBOL_ROWS = {"christa mark": "?", "quest mark": "?"}


class SymbolsFile:
    """settings/symbols.csv as Talon watches it: read on registration and on each save."""

    def watch(self, path, mode="r"):
        def register(callback):
            self.path, self.callback = path, callback
            self.save()
            return callback

        return register

    def save(self, extra_row=""):
        with open(self.path, encoding="utf-8") as f:
            text = f.read() + extra_row
        file = io.StringIO(text)
        file.name = self.path
        self.callback(file)


@pytest.fixture
def symbols_file(monkeypatch):
    file = SymbolsFile()
    monkeypatch.setattr(talon.resource, "watch", file.watch)
    return file


@pytest.fixture
def symbols(monkeypatch, symbols_file):
    """core/keys/symbols.py, freshly loaded the way a boot loads it."""
    name = "core.keys.symbols"
    spec = importlib.util.find_spec(name)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def replacements_file(monkeypatch, tmp_path):
    path = tmp_path / "phrase_replacements.csv"
    path.write_text(REPLACEMENTS_CSV, encoding="utf-8")
    monkeypatch.setattr(phrase_replacer, "REPLACEMENTS_FILE", path)


def spoken_lists(symbols):
    return {
        "commands": symbols.ctx.lists["user.symbol_key"],
        "dictation": symbols.ctx.lists["user.punctuation"],
        "dragon dictation": symbols.ctx_dragon.lists["user.punctuation"],
    }


def test_boot_adds_the_symbol_rows_to_every_symbol_list(symbols, capsys):
    phrase_replacer.on_ready()

    for where, spoken in spoken_lists(symbols).items():
        assert SYMBOL_ROWS.items() <= spoken.items(), where
        assert spoken["question mark"] == "?", where
    assert "Symbol injection failed" not in capsys.readouterr().out


def test_saving_symbols_csv_keeps_the_symbol_rows(symbols, symbols_file):
    phrase_replacer.on_ready()

    symbols_file.save(extra_row="§,both,section sign\n")

    for where, spoken in spoken_lists(symbols).items():
        assert SYMBOL_ROWS.items() <= spoken.items(), where
        assert spoken["section sign"] == "§", where
