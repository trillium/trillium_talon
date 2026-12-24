"""Word and command rows of phrase_replacements.csv keep working beside the user's words.

Intent: word rows still correct dictation after settings/words_to_replace.csv is saved,
and command rows can be spoken as well as the words of vocabulary.talon-list. Both broke:
a save dropped the word rows until Talon restarted, and the command rows were the only
user.vocabulary entries the live speech grammar held.
"""

import importlib.util
import io
import re
import sys

import pytest
import talon

# Rows of the shipped phrase_replacements.csv and vocabulary.talon-list, copied so that
# editing those files, which the user does by hand, cannot fail these tests.
REPLACEMENTS_CSV = """\
Type,Replacement,Original
word,JSON,jason
word,JSON,Jason
word,JSON file,jason file
word,JSON file,Jason file
command,nuke left,new cleft
command,nuke left,new left
"""
VOCABULARY_TALON_LIST = {"under documented": "under-documented", "nmap": "nmap"}

CAPTURES_WITH_VOCABULARY = [
    "word",
    "text",
    "prose",
    "raw_prose",
    "user.text",
    "user.prose",
    "user.raw_prose",
]


class TalonBoot:
    """The scripts under test, freshly loaded, with what they registered with Talon."""

    def __init__(self, monkeypatch, settings_dir):
        self.watched, self.contexts, self.capture_rules = {}, [], {}
        boot = self

        class Context(talon.Context):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                boot.contexts.append(self)

            def capture(self, name, rule=None):
                boot.capture_rules[name] = rule
                return super().capture(name, rule)

        class Module(talon.Module):
            def capture(self, rule=None):
                def register(func):
                    boot.capture_rules[func.__name__] = rule
                    return func

                return register

        def watch(path):
            def register(callback):
                self.watched[path.rsplit("/", 1)[-1]] = (path, callback)
                self.save(path.rsplit("/", 1)[-1])
                return callback

            return register

        monkeypatch.setattr(talon, "Context", Context)
        monkeypatch.setattr(talon, "Module", Module)
        monkeypatch.setattr(talon.resource, "watch", watch)

        vocabulary_file = Context()
        vocabulary_file.lists["user.vocabulary"] = VOCABULARY_TALON_LIST

        def load(name):
            spec = importlib.util.find_spec(name)
            module = importlib.util.module_from_spec(spec)
            monkeypatch.setitem(sys.modules, name, module)
            spec.loader.exec_module(module)
            return module

        # Loaded afresh too: test_create_spoken_forms.py swaps the shared module's
        # track_csv_list for the whole session, and that one never watches a file.
        load("core.user_settings").SETTINGS_DIR = settings_dir
        self.vocabulary = load("core.vocabulary.vocabulary")
        self.text_and_dictation = load("core.text.text_and_dictation")
        self.phrase_replacer = load("trillium.core.phrase_replacer.phrase_replacer")

    def save(self, file_name, extra_row=""):
        path, callback = self.watched[file_name]
        with open(path, encoding="utf-8") as f:
            file = io.StringIO(f.read() + extra_row)
        file.name = path
        callback(file)

    def dictate(self, *words):
        return list(self.vocabulary.OverwrittenActions.replace_words(words))

    def spoken_forms(self, capture):
        """What a capture's lists accept, as Talon resolves them: of the contexts that
        define a list, one wins and the others' entries are not merged in."""
        spoken = {}
        for name in re.findall(r"\{(user\.\w+)\}", self.capture_rules[capture]):
            defined = [c.lists[name] for c in self.contexts if name in c.lists]
            if defined:
                spoken.update(defined[-1])
        return spoken


@pytest.fixture
def boot(monkeypatch, tmp_path):
    boot = TalonBoot(monkeypatch, tmp_path)
    path = tmp_path / "phrase_replacements.csv"
    path.write_text(REPLACEMENTS_CSV, encoding="utf-8")
    monkeypatch.setattr(boot.phrase_replacer, "REPLACEMENTS_FILE", path)
    boot.phrase_replacer.on_ready()
    return boot


@pytest.mark.parametrize("heard", ["jason", "Jason"])
def test_word_rows_correct_dictation_after_words_to_replace_is_saved(boot, heard):
    assert boot.dictate("open", heard, "file") == ["open", "JSON file"]

    boot.save("words_to_replace.csv", extra_row="cache,cash\n")

    assert boot.dictate("open", heard, "file") == ["open", "JSON file"]
    assert boot.dictate("cash", "january") == ["cache", "January"]


@pytest.mark.parametrize("capture", CAPTURES_WITH_VOCABULARY)
def test_command_rows_and_vocabulary_words_can_both_be_spoken(boot, capture):
    spoken = boot.spoken_forms(capture)

    assert spoken["new cleft"] == "nuke left"
    assert spoken["under documented"] == "under-documented"


def test_a_single_word_can_be_a_command_row(boot):
    class Match:
        misheard_phrases = "nuke left"

    assert boot.text_and_dictation.word(Match()) == "nuke left"
