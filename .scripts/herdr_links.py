#!/usr/bin/env python3
"""
herdr-links — extract URLs from herdr panes, numbered for voice control.

Default: scan all live panes, print numbered URL list, open by number.
--json: structured JSON output with per-pane and aggregated data.
--focused: scan only the focused pane.
--pane ID: scan a single pane.
--workspace ID: scan panes in a workspace.
--tab ID: scan panes in a tab.
--machine NAME: scan a saved remote machine (herdr label, id or ssh target).
--min-count N: include only URLs appearing in >= N panes (default 1).
--local: include localhost/127.0.0.1 URLs (excluded by default).

Talon runs this copy for the links overlay (trillium/herdr_links/links_scan.py), often
with the python3 that macOS ships, so it must keep running on Python 3.9.
"""

import argparse
import json
import re
import subprocess
import sys
import time

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[mGKHF]|\x1b\][^\x07]*\x07|\x1b[=>]")
URL_RE = re.compile(r"https?://[^\s<>\"')}\]]+|http://localhost:[0-9]+[^\s<>\"')}\]]*")
TRAILING_PUNCT = ".,)]"
HERDR_TIMEOUT = 10

# Set by --machine: every herdr call then goes to that saved machine.
MACHINE = None


def run_herdr(args, machine=None):
    machine = machine or MACHINE
    argv = ["herdr", *(["--machine", machine] if machine else []), *args]
    try:
        return subprocess.run(
            argv, capture_output=True, text=True, timeout=HERDR_TIMEOUT
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            argv, 124, stdout="", stderr=f"timed out after {HERDR_TIMEOUT}s"
        )


def resolve_machine(name):
    """Saved-machine label for a label, id or ssh target (`herdr machine list`
    columns: id, label, ssh target, ...). Unknown names pass through."""
    result = run_herdr(["machine", "list"], machine=None)
    for line in result.stdout.splitlines():
        cols = line.split("\t")
        if len(cols) >= 3 and name in (cols[0], cols[1], cols[2]):
            return cols[1]
    return name


def strip_ansi(text):
    return ANSI_RE.sub("", text)


def clean_url(url):
    while url and url[-1] in TRAILING_PUNCT:
        url = url[:-1]
    return url


def extract_urls(text):
    """Return list of (url, context) in order of first appearance, deduped."""
    seen = {}
    order = []
    for line in text.splitlines():
        clean_line = line.strip()
        for match in URL_RE.finditer(line):
            url = clean_url(match.group(0))
            if not url:
                continue
            context = clean_line[:100]
            if url not in seen:
                seen[url] = {"url": url, "context": context, "count": 0}
                order.append(url)
            seen[url]["count"] += 1
    return [seen[u] for u in order]


def pane_label(pane):
    return pane.get("label") or pane.get("terminal_title_stripped") or pane["pane_id"]


def scan_pane(pane):
    pane_id = pane["pane_id"]
    entry = {
        "pane_id": pane_id,
        "workspace_id": pane.get("workspace_id"),
        "tab_id": pane.get("tab_id"),
        "focused": bool(pane.get("focused")),
        "agent_status": pane.get("agent_status"),
        "cwd": pane.get("cwd"),
        "label": pane_label(pane),
        "urls": [],
    }

    result = run_herdr(
        ["pane", "read", pane_id, "--source", "recent", "--format", "text"]
    )
    if result.returncode != 0:
        entry["read_error"] = (
            result.stderr or result.stdout or "unknown error"
        ).strip()
        return entry

    text = strip_ansi(result.stdout)
    entry["urls"] = extract_urls(text)
    return entry


def build_all_urls(panes, min_count, include_local=False):
    agg = {}
    for pane in panes:
        for u in pane["urls"]:
            url = u["url"]
            if not include_local and any(
                x in url.lower() for x in ["localhost", "127.0.0.1", "macbook"]
            ):
                continue
            if url not in agg:
                agg[url] = {"url": url, "panes": [], "total_count": 0}
            agg[url]["panes"].append(pane["pane_id"])
            agg[url]["total_count"] += u["count"]

    all_urls = [v for v in agg.values() if v["total_count"] >= min_count]
    all_urls.sort(key=lambda x: x["total_count"], reverse=True)
    return all_urls


def main():
    parser = argparse.ArgumentParser(
        description="Scan Herdr panes for URLs, numbered for voice control"
    )
    parser.add_argument(
        "open",
        nargs="?",
        help="open URL by number (e.g., 'herdr-links open 3')",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="output structured JSON instead of numbered list",
    )
    parser.add_argument(
        "--focused", action="store_true", help="scan only the focused pane"
    )
    parser.add_argument("--pane", help="scan a single pane id")
    parser.add_argument("--workspace", help="scan all panes in a workspace")
    parser.add_argument("--tab", help="scan all panes in a tab id")
    parser.add_argument(
        "--machine",
        help="scan a saved remote machine (herdr label, id or ssh target)",
    )
    parser.add_argument(
        "--min-count",
        type=int,
        default=1,
        help="minimum total count for aggregated URLs (default 1)",
    )
    parser.add_argument(
        "--local",
        action="store_true",
        help="include localhost/127.0.0.1/macbook URLs (excluded by default)",
    )

    args = parser.parse_args()

    global MACHINE
    if args.machine:
        MACHINE = resolve_machine(args.machine)

    # Determine which panes to scan
    focused_pane_id = None
    current_result = run_herdr(["pane", "current"])
    if current_result.returncode == 0:
        try:
            current_data = json.loads(current_result.stdout)
            focused_pane_id = current_data["result"]["pane"]["pane_id"]
        except (json.JSONDecodeError, KeyError, TypeError):
            focused_pane_id = None

    if args.pane:
        # Scan single pane
        target_panes = [
            {
                "pane_id": args.pane,
                "workspace_id": None,
                "focused": args.pane == focused_pane_id,
                "agent_status": None,
                "cwd": None,
                "label": None,
            }
        ]
        list_args = []
        if args.workspace:
            list_args = ["--workspace", args.workspace]
        list_result = run_herdr(["pane", "list", *list_args])
        if list_result.returncode == 0:
            try:
                all_panes = json.loads(list_result.stdout)["result"]["panes"]
                match = next((p for p in all_panes if p["pane_id"] == args.pane), None)
                if match:
                    target_panes = [match]
            except (json.JSONDecodeError, KeyError, TypeError):
                pass
    elif args.focused:
        # Scan only focused pane
        if focused_pane_id is None:
            if args.json:
                print(
                    json.dumps({"error": "could not determine focused pane"}, indent=2)
                )
            else:
                print("herdr-links: could not determine focused pane", file=sys.stderr)
            sys.exit(1)
        list_result = run_herdr(["pane", "list"])
        target_panes = []
        if list_result.returncode == 0:
            try:
                all_panes = json.loads(list_result.stdout)["result"]["panes"]
                match = next(
                    (p for p in all_panes if p["pane_id"] == focused_pane_id), None
                )
                if match:
                    target_panes = [match]
            except (json.JSONDecodeError, KeyError, TypeError):
                pass
        if not target_panes:
            target_panes = [
                {
                    "pane_id": focused_pane_id,
                    "workspace_id": None,
                    "focused": True,
                    "agent_status": None,
                    "cwd": None,
                    "label": None,
                }
            ]
    else:
        # Scan all panes (optionally filtered by workspace)
        list_args = []
        if args.workspace:
            list_args = ["--workspace", args.workspace]
        list_result = run_herdr(["pane", "list", *list_args])
        if list_result.returncode != 0:
            if args.json:
                print(
                    json.dumps(
                        {
                            "error": "herdr pane list failed",
                            "detail": (
                                list_result.stderr or list_result.stdout
                            ).strip(),
                        },
                        indent=2,
                    )
                )
            else:
                print("herdr-links: could not reach herdr", file=sys.stderr)
            sys.exit(1)
        try:
            target_panes = json.loads(list_result.stdout)["result"]["panes"]
        except (json.JSONDecodeError, KeyError, TypeError) as e:
            if args.json:
                print(
                    json.dumps(
                        {
                            "error": "could not parse herdr pane list output",
                            "detail": str(e),
                        },
                        indent=2,
                    )
                )
            else:
                print(
                    f"herdr-links: could not parse herdr output: {e}",
                    file=sys.stderr,
                )
            sys.exit(1)
        if args.tab:
            target_panes = [p for p in target_panes if p.get("tab_id") == args.tab]

    # Scan panes for URLs
    scanned = [scan_pane(p) for p in target_panes]

    # Sort by focused first
    if not args.pane and not args.focused:
        scanned.sort(key=lambda e: (not e["focused"],))

    # Aggregate URLs
    all_urls = build_all_urls(scanned, args.min_count, args.local)

    # JSON output mode
    if args.json:
        output = {
            "machine": MACHINE,
            "focused_pane": focused_pane_id,
            "scanned_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "panes": scanned,
            "all_urls": all_urls,
        }
        print(json.dumps(output, indent=2))
        return

    # Numbered list output mode (default)
    if not all_urls:
        print("herdr-links: no URLs found", file=sys.stderr)
        sys.exit(0)

    # Handle "open N" command
    if args.open:
        try:
            idx = int(args.open) - 1
            if idx < 0 or idx >= len(all_urls):
                print(f"herdr-links: no URL #{args.open}", file=sys.stderr)
                sys.exit(1)
            url = all_urls[idx]["url"]
            print(f"Opening: {url}")
            subprocess.run(["interceptor", "open", url])
            sys.exit(0)
        except ValueError:
            print(f"herdr-links: invalid number: {args.open}", file=sys.stderr)
            sys.exit(1)

    # Print numbered list
    total = len(all_urls)
    width = 2
    if total > 99:
        width = 3

    for n, entry in enumerate(all_urls, 1):
        url = entry["url"]
        pane_ids = ", ".join(entry["panes"][:3])
        if len(entry["panes"]) > 3:
            pane_ids += f", +{len(entry['panes']) - 3}"
        src = f"[{pane_ids}]"
        print(f"{n:>{width}}  {url:<55} {src}")


if __name__ == "__main__":
    main()
