"""Background AI agent for ticket refinement."""

import datetime as dt
import os
import shutil
import subprocess
from pathlib import Path

# The shell config checkout keeps ask-user.sh in a submodule that is on no PATH.
ASK_CHECKOUT = Path("bashrc_public/commandline-ai-ask/bin/ask-user.sh")
OPS_DB = str(Path.home() / ".openclaw" / ".ops" / "beads.db")
CLAUDE_BIN = "/opt/homebrew/bin/claude"
LOG_DIR = Path.home() / ".talon" / "ticket_logs"


def _find_ask_cmd(path: str) -> str | None:
    """The ask-user.sh this computer has: in the shell config checkout, else on path."""
    checkout = Path.home() / ASK_CHECKOUT
    if os.access(checkout, os.X_OK):
        return str(checkout)
    return shutil.which("ask-user.sh", path=path)


def _ask_tool(ask_cmd: str | None) -> str:
    if ask_cmd is None:
        return ""
    return f"""### Ask the user a question
Run this in bash:
```
{ask_cmd} -m "Your question here"
```
This opens VSCode with your question. The user types their answer, saves, and closes VSCode. The answered content is returned on stdout.

"""


def _ask_rules(ask_cmd: str | None) -> str:
    if ask_cmd is None:
        return "- You have no way to ask the user questions: file the ticket from the dictation alone."
    return """- Ask 1-3 focused questions to clarify the idea. The user dictated this by voice so keep it quick.
- If the idea is already clear from the dictation, you may skip questions and file directly.
- Maximum 3 rounds of questions. After that, file with what you have.
- If ask fails or the user provides no answer, file the ticket with what you have rather than looping."""


def _build_prompt(
    raw_text: str, scope: str, raw_scope: str, ask_cmd: str | None
) -> str:
    """Build the prompt for the background Claude agent."""
    return f"""You are a ticket refinement agent. A user just dictated a raw idea via voice. Your job is to refine it into a well-structured ops ticket.

## Raw Dictation
{raw_text}

## Scope
{scope} (utterance: "{raw_scope}")

## Tools Available

{_ask_tool(ask_cmd)}### File the ticket to ops
When you have enough information, create the ticket:
```
ops --db {OPS_DB} create --title "Clear, concise title" --type task --labels "ticket,{scope}" --description "Full description" --silent
```

### Notify the user
After filing, show a macOS notification:
```
osascript -e 'display notification "Filed: ISSUE-ID - TITLE" with title "Ticket Filed"'
```

## Rules
{_ask_rules(ask_cmd)}
- For the ticket title: make it actionable and specific (imperative form, e.g. "Add X to Y").
- For the description: synthesize the raw dictation + answers into a clear description. Include the original raw dictation at the bottom under "## Raw Dictation".
- After filing, always show the macOS notification.
- Output a final summary line: "Filed: <issue-id> - <title>"
"""


def _build_env() -> dict:
    """Build environment for the background Claude process."""
    env = os.environ.copy()
    extra_paths = [
        "/Users/trilliumsmith/bin",
        "/opt/homebrew/bin",
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
    ]
    env["PATH"] = ":".join(extra_paths) + ":" + env.get("PATH", "")
    return env


def spawn_refinement_agent(raw_text: str, scope: str, raw_scope: str):
    """Spawn background Claude agent to refine and file a ticket."""
    env = _build_env()
    prompt = _build_prompt(raw_text, scope, raw_scope, _find_ask_cmd(env["PATH"]))

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    log_file = LOG_DIR / f"ticket-{timestamp}.log"

    print(f"[ticket] Spawning refinement agent, log: {log_file}")

    try:
        with open(log_file, "w") as log_f:
            subprocess.Popen(
                [
                    CLAUDE_BIN,
                    "-p",
                    prompt,
                    "--model",
                    "sonnet",
                    "--permission-mode",
                    "bypassPermissions",
                    "--allowedTools",
                    "Bash",
                    "--no-session-persistence",
                ],
                start_new_session=True,
                stdout=log_f,
                stderr=log_f,
                env=env,
            )
    except Exception as e:
        print(f"[ticket] Failed to spawn agent: {e}")
