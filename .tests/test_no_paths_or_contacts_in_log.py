"""Folder paths and contact details stay out of talon.log.

Source: a privacy fix. Under Talon, print and logging both go to talon.log. Restoring a
window whose folder was gone printed the folder's path, and so did a herdr alias whose
folder had no tab. A contact that was incomplete, unreadable or oddly written was logged
with its name, email address and nicknames.

The public talon_recall package is copied from these files, and its own tests make the
same demand.
"""

import talon

if hasattr(talon, "test_mode"):
    import json
    import subprocess

    import pytest

    def _log_without(private_words, log):
        """Check everything logged so far for private words, and return it."""
        log_text = log()
        assert [word for word in private_words if word in log_text] == []
        return log_text

    # ── Folders ──

    @pytest.mark.parametrize("app", ["Code", "Terminal"])
    def test_restoring_a_window_whose_folder_is_gone(
        load_plugin, talon_actions, monkeypatch, tmp_path, log, app
    ):
        plugin = load_plugin("plugin.recall.recall_revive")
        recalled = []
        talon_actions.register_test_action("user", "recall_window", recalled.append)
        window = {
            "id": 4242,
            "app": app,
            "path": str(tmp_path / "example-clinic" / "patients"),
        }
        monkeypatch.setitem(plugin.saved_windows, "letters", window)

        plugin.Actions.restore_window("letters")

        assert recalled == ["letters"]
        assert "window 4242" in _log_without(("clinic", "patients"), log)

    def test_herdr_alias_whose_folder_has_no_tab(load_plugin, monkeypatch, log):
        plugin = load_plugin("plugin.recall.herdr_focus")
        agents = {"result": {"agents": [{"pane_id": "w2:p2", "cwd": "/srv/other"}]}}
        commands = []

        def run(command, **options):
            commands.append(command[1:])
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(agents))

        monkeypatch.setattr(plugin.subprocess, "run", run)

        plugin.Actions.herdr_focus_tab("cwd:work/example-clinic")

        assert commands == [["agent", "list"]]
        assert "no herdr tab found" in _log_without(("clinic", "work/"), log)

    # ── Contacts ──

    @pytest.fixture
    def load_contacts(load_plugin, monkeypatch, tmp_path):
        """Call it with the text of the two contact files for the spoken emails."""
        watched = []

        def watch(path):
            return lambda fn: watched.append((path, fn)) or fn

        monkeypatch.setattr(talon.resource, "watch", watch, raising=False)

        def load(contacts_json="[]", contacts_csv="Name,Email\n"):
            settings = load_plugin("core.user_settings")
            # The default folder is the checkout's own private folder.
            monkeypatch.setattr(settings, "PRIVATE_DIR", tmp_path)
            (tmp_path / "contacts.json").write_text(contacts_json)
            (tmp_path / "contacts.csv").write_text(contacts_csv)
            contacts = load_plugin("core.contacts.contacts")
            # Talon reads a watched file only once the script that watches it has loaded.
            for path, on_update in watched:
                with open(path) as file:
                    on_update(file)
            return contacts.ctx.lists["user.contact_emails"]

        return load

    DANA = {
        "email": "dana@example.com",
        "full_name": "Dana Whitlock",
        "nicknames": ["Dee"],
    }
    DANA_SPOKEN = {
        "Dana Whitlock": "dana@example.com",
        "Dana": "dana@example.com",
        "Dee": "dana@example.com",
    }
    PRIVATE_WORDS = ("priya", "prya", "raman", "pree", "peach", "example.org")

    @pytest.mark.parametrize(
        "contact, reason",
        [
            (
                {"full_name": "Priya Raman", "nicknames": ["Peaches"]},
                "skipping contact 2 in contacts.json: no email",
            ),
            (
                {
                    "email": "priya@example.org",
                    "full_name": None,
                    "nicknames": ["Peaches"],
                },
                "error parsing contact 2 in contacts.json (typeerror)",
            ),
            (
                "Priya Raman",
                "error parsing contact 2 in contacts.json (attributeerror)",
            ),
        ],
        ids=["no email", "no name", "not a contact"],
    )
    def test_contact_that_is_skipped(load_contacts, log, contact, reason):
        emails = load_contacts(contacts_json=json.dumps([DANA, contact]))

        assert emails == DANA_SPOKEN
        assert reason in _log_without(PRIVATE_WORDS, log)

    @pytest.mark.parametrize(
        "names, spoken, reason",
        [
            (
                {"full_name": "Pree Raman Jr: Priya Raman"},
                "Priya",
                "pronunciation parts don't match name parts for contact 2",
            ),
            (
                {"full_name": "Pree Prya: Priya Priya"},
                "Prya",
                "multiple different pronunciations found for part of the name of contact 2",
            ),
            (
                {
                    "full_name": "Priya Raman",
                    "nicknames": ["Pea: Peaches", "Peach: Peaches"],
                },
                "Peach",
                "multiple different pronunciations found for a nickname of contact 2",
            ),
        ],
        ids=["uneven name", "repeated name", "repeated nickname"],
    )
    def test_contact_with_unclear_pronunciation(
        load_contacts, log, names, spoken, reason
    ):
        contact = {"email": "priya@example.org", **names}

        emails = load_contacts(contacts_json=json.dumps([DANA, contact]))

        assert emails[spoken] == "priya@example.org"
        assert reason in _log_without(PRIVATE_WORDS, log)

    @pytest.mark.parametrize(
        "contacts_csv, spoken, reason",
        [
            (
                "Name,Email\nDana,dana@example.com\nPriya Raman,\n",
                {"Dana": "dana@example.com"},
                "skipping a contact in contacts.csv: no email",
            ),
            (
                "Name,Email\nDana,dana@example.com\nPriya,priya@example.org,Peaches\n",
                {"Dana": "dana@example.com", "Priya": "priya@example.org"},
                "more than two values in row 3.",
            ),
            (
                "Priya,priya@example.org\nDana,dana@example.com\n",
                {"Dana": "dana@example.com"},
                "malformed headers. should be ['name', 'email'].",
            ),
        ],
        ids=["no email", "extra value", "no header row"],
    )
    def test_contacts_csv_row_that_is_not_as_expected(
        load_contacts, log, contacts_csv, spoken, reason
    ):
        emails = load_contacts(contacts_csv=contacts_csv)

        assert emails == spoken
        assert reason in _log_without(PRIVATE_WORDS, log)
