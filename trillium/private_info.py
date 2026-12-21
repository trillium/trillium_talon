import json
from pathlib import Path

from talon import Module, actions, app

mod = Module()

# Values stay out of the public repo: this file is git-ignored and copied by
# hand to every Mac that runs Talon.
PRIVATE_FILE = Path(__file__).with_name("info_private.json")


def load_private_info(path: Path = PRIVATE_FILE) -> dict:
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}


@mod.action_class
class Actions:
    def insert_private_info(key: str):
        """Insert a personal detail kept in the git-ignored info_private.json"""
        value = load_private_info().get(key)
        if value is None:
            app.notify(f"No '{key}' in {PRIVATE_FILE.name}; copy it to this Mac")
            return
        actions.insert(value)
