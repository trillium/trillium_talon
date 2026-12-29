# Cursorless sentences into the Hatfall game page

`trillium/plugin/hatfall/hatfall_cursorless.py` is a Talon context active only while the front window's title is
`Hatfall` (the browser may add ` - Google Chrome` and the like). It turns on `user.cursorless`, so the normal spoken
Cursorless commands match, and it overrides the three `private_cursorless_run_rpc_command_*` actions. For a
`cursorless.command` it types the phrase's spoken words into the page's sentence box and presses Enter, once per phrase;
the page's own parser makes one turn of them. VS Code and every other window are untouched.

- The page's sentence box must have keyboard focus. The board view does not focus it when it opens, so click it once.
- A phrase that chains several Cursorless commands is sent whole once, not once per command.
- Editor-only commands (settings, sidebar, cheat sheet) do nothing there.
- Check by speaking, or `actions.mimic("swap drum with each")` in the REPL with the page in front.
