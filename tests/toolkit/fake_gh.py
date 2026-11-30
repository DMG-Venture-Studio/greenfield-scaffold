#!/usr/bin/env python3
"""A gh that keeps a repository's labels, issues, rules, environments and variables in a JSON file.

Copied to a folder on PATH as `gh` by the toolkit tests. State lives in $FAKEGH_STATE; every command that would
change GitHub is appended to $FAKEGH_WRITES, one line each, so a test can count writes. It answers in the shapes
the real gh 2.96 prints (checked against a public repository): an issue's state in capitals, `stateReason`,
`parent` as an object or null, `blockedBy` as {"nodes": [...]}. A name in $FAKEGH_REFUSE makes any command
whose arguments contain it fail, as a missing permission would.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

STATE = Path(os.environ["FAKEGH_STATE"])
WRITES = Path(os.environ["FAKEGH_WRITES"])
EMPTY = {"labels": {}, "issues": {}, "rulesets": {}, "environments": [], "variables": {}, "board": {}}
STATUS_OPTIONS = {"Todo": "opt-todo", "In Progress": "opt-doing", "Done": "opt-done"}


def flag(args: list[str], name: str, default: str = "") -> str:
    return args[args.index(name) + 1] if name in args else default


def flags(args: list[str], name: str) -> list[str]:
    return [args[i + 1] for i, arg in enumerate(args) if arg == name]


def numbers(text: str) -> list[int]:
    return [int(part) for part in text.split(",") if part]


def issue_view(issue: dict) -> dict:
    return {
        "number": issue["number"],
        "title": issue["title"],
        "body": issue["body"],
        "url": f"https://github.com/example/repo/issues/{issue['number']}",
        "comments": [{"body": body} for body in issue["comments"]],
        "state": "CLOSED" if issue["closed"] else "OPEN",
        "stateReason": issue["reason"],
        "labels": [{"name": name} for name in issue["labels"]],
        "parent": {"number": issue["parent"]} if issue["parent"] else None,
        "blockedBy": {"nodes": [{"number": n} for n in issue["blocked_by"]], "totalCount": len(issue["blocked_by"])},
    }


def label(state: dict, args: list[str]) -> str:
    verb = args[0]
    if verb == "list":
        return json.dumps([{"name": name, **value} for name, value in state["labels"].items()])
    state["labels"][args[1]] = {"color": flag(args, "--color"), "description": flag(args, "--description")}
    return ""


def issue(state: dict, args: list[str], stdin: str) -> str:
    verb, issues = args[0], state["issues"]
    if verb == "list":
        wanted, which = flag(args, "--label"), flag(args, "--state", "open")
        rows = [i for i in issues.values() if wanted in i["labels"] and (which == "all" or not i["closed"])]
        return json.dumps([issue_view(i) for i in rows])
    if verb == "create":
        number = max([int(n) for n in issues] or [0]) + 1
        issues[str(number)] = {
            "number": number,
            "title": flag(args, "--title"),
            "body": stdin,
            "closed": False,
            "reason": "",
            "labels": flags(args, "--label"),
            "parent": None,
            "blocked_by": [],
            "comments": [],
        }
        return f"https://github.com/example/repo/issues/{number}\n"
    if args[1] not in issues:
        sys.exit(f"fake gh: no issue {args[1]}")
    target = issues[args[1]]
    if verb == "view":
        return json.dumps(issue_view(target))
    if verb == "edit":
        target["title"] = flag(args, "--title", target["title"])
        if "--body-file" in args:
            target["body"] = stdin
        keep = [name for name in target["labels"] if name not in flag(args, "--remove-label").split(",")]
        target["labels"] = keep + [name for name in flag(args, "--add-label").split(",") if name and name not in keep]
        if "--parent" in args:
            target["parent"] = int(flag(args, "--parent"))
        if "--remove-parent" in args:
            target["parent"] = None
        blocked = set(target["blocked_by"]) | set(numbers(flag(args, "--add-blocked-by")))
        target["blocked_by"] = sorted(blocked - set(numbers(flag(args, "--remove-blocked-by"))))
    if verb in {"close", "reopen", "comment"}:
        comment = flag(args, "--comment") or flag(args, "--body") or stdin
        target["comments"] += [comment] if comment else []
    if verb == "close":
        target["closed"] = True
        target["reason"] = flag(args, "--reason", "completed").upper().replace(" ", "_")
    if verb == "reopen":
        target["closed"], target["reason"] = False, ""
    return ""


def api(state: dict, args: list[str], stdin: str) -> str:
    method = flag(args, "-X", "GET")
    path = next(arg for arg in args if arg.startswith("repos/"))
    tail = path.split("?")[0].split("/", 3)[3] if path.count("/") >= 3 else ""
    if tail == "rulesets" and method == "GET":
        return json.dumps([{"id": int(number), "name": rule["name"]} for number, rule in state["rulesets"].items()])
    if tail == "rulesets":
        number = str(max([int(n) for n in state["rulesets"]] or [0]) + 1)
        state["rulesets"][number] = json.loads(stdin)
        return "{}"
    if tail.startswith("rulesets/"):
        number = tail.split("/")[1]
        if method == "PUT":
            state["rulesets"][number] = json.loads(stdin)
        return json.dumps(state["rulesets"][number] | {"id": int(number)})
    if tail == "environments":
        return json.dumps({"environments": [{"name": name} for name in state["environments"]]})
    if tail.startswith("environments/"):
        state["environments"].append(tail.split("/")[1])
        return "{}"
    sys.exit(f"fake gh: no such endpoint {method} {path}")


def project(state: dict, args: list[str]) -> str:
    """A Project with one Status field; it answers only to the token the test names in FAKEGH_BOARD_TOKEN."""
    if os.environ.get("GH_TOKEN") != os.environ.get("FAKEGH_BOARD_TOKEN", "board-token"):
        sys.exit("fake gh: this token cannot reach the Project")
    verb, board = args[0], state["board"]
    if verb == "view":
        return json.dumps({"id": "project-1"})
    if verb == "field-list":
        options = [{"name": name, "id": option} for name, option in STATUS_OPTIONS.items()]
        return json.dumps({"fields": [{"name": "Status", "id": "field-status", "options": options}]})
    if verb == "item-list":
        rows = [{"id": row["id"], "status": row["status"], "content": {"url": url}} for url, row in board.items()]
        return json.dumps({"items": rows})
    if verb == "item-add":
        url = flag(args, "--url")
        board[url] = {"id": f"item-{len(board) + 1}", "status": ""}
        return json.dumps({"id": board[url]["id"]})
    names = {option: name for name, option in STATUS_OPTIONS.items()}
    row = next(row for row in board.values() if row["id"] == flag(args, "--id"))
    row["status"] = names[flag(args, "--single-select-option-id")]
    return ""


def variable(state: dict, args: list[str]) -> str:
    if args[0] == "list":
        return json.dumps([{"name": name, "value": value} for name, value in state["variables"].items()])
    state["variables"][args[1]] = flag(args, "--body")
    return ""


def is_write(args: list[str]) -> bool:
    if args[0] == "api":
        return flag(args, "-X", "GET") != "GET"
    return args[1] not in {"list", "view", "field-list", "item-list"}


def main() -> int:
    args = sys.argv[1:]
    refuse = os.environ.get("FAKEGH_REFUSE", "")
    if refuse and any(refuse in arg for arg in args):
        sys.stderr.write(f"HTTP 403: Resource not accessible ({refuse})\n")
        return 1
    state = json.loads(STATE.read_text()) if STATE.exists() else json.loads(json.dumps(EMPTY))
    stdin = "" if sys.stdin.isatty() else sys.stdin.read()
    if is_write(args):
        with WRITES.open("a") as log:
            log.write(" ".join(args) + "\n")
    group, rest = args[0], args[1:]
    if group == "repo":
        out = "example/repo\n"
    elif group == "label":
        out = label(state, rest)
    elif group == "issue":
        out = issue(state, rest, stdin)
    elif group == "project":
        out = project(state, rest)
    elif group == "variable":
        out = variable(state, rest)
    elif group == "api":
        out = api(state, rest, stdin)
    else:
        sys.exit(f"fake gh: no such command {group}")
    STATE.write_text(json.dumps(state))
    sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
