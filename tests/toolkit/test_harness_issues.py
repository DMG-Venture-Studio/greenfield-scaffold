"""harness_issues.py against a fake gh: a resolved finding's issue closes, an open one is not duplicated, a new one
is created, one below the severity threshold is not, and the rollup issue is created once. A finding whose issue
a person closed as not planned is not filed again, and one that comes back after being resolved reopens its old
issue instead of getting a new number."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

FAKE_GH = """#!/bin/sh
echo "$*" >> "$FAKEGH_LOG"
case "$1 $2" in
  "label list") echo '[{"name":"harness"}]' ;;
  "issue list")
    case "$*" in
      *harness-audit*) echo '[]' ;;
      *) echo '[{"number":7,"title":"old","state":"OPEN","stateReason":"","body":"<!-- harness-finding: aaaaaaaaaa -->"},
               {"number":8,"title":"kept","state":"OPEN","stateReason":"","body":"<!-- harness-finding: bbbbbbbbbb -->"},
               {"number":5,"title":"declined","state":"CLOSED","stateReason":"NOT_PLANNED",
                "body":"<!-- harness-finding: eeeeeeeeee -->"},
               {"number":6,"title":"back","state":"CLOSED","stateReason":"COMPLETED",
                "body":"<!-- harness-finding: ffffffffff -->"}]' ;;
    esac ;;
  *) cat >/dev/null ;;
esac
"""
REPORT = {
    "head": "abc1234",
    "generated": "2026-10-08T12:00:00",
    "metrics": {"session_start_bytes": 23406},
    "findings": [
        {
            "id": "bbbbbbbbbb",
            "lens": "context",
            "key": "k1",
            "severity": "high",
            "message": "still open",
            "evidence": [],
        },
        {"id": "cccccccccc", "lens": "truth", "key": "k2", "severity": "high", "message": "new high", "evidence": []},
        {"id": "dddddddddd", "lens": "state", "key": "k3", "severity": "medium", "message": "below", "evidence": []},
        {"id": "eeeeeeeeee", "lens": "truth", "key": "k4", "severity": "high", "message": "declined", "evidence": []},
        {"id": "ffffffffff", "lens": "truth", "key": "k5", "severity": "high", "message": "back", "evidence": []},
    ],
}


def test_issue_sync_closes_resolved_keeps_open_and_creates_new():
    tmp = Path(tempfile.mkdtemp())
    (tmp / "gh").write_text(FAKE_GH)
    (tmp / "gh").chmod(0o755)
    (tmp / "report.json").write_text(json.dumps(REPORT))
    env = dict(os.environ, PATH=f"{tmp}:{os.environ['PATH']}", FAKEGH_LOG=str(tmp / "log"))
    script = Path(__file__).resolve().parents[2] / "plugins" / "greenfield" / "engine" / "toolkit" / "harness_issues.py"
    out = subprocess.run(
        [sys.executable, str(script), str(tmp / "report.json")],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    ).stdout
    calls = (tmp / "log").read_text().splitlines()
    assert json.loads(out) == {"created": 1, "closed": 1, "reopened": 1, "open_before": 2, "eligible": 4}
    assert any(c.startswith("issue reopen 6 ") for c in calls) and not any(" 5 " in f"{c} " for c in calls)
    assert any("--state all --limit 5000" in c for c in calls)
    assert "issue close 7 --reason completed" in calls and not any(c.startswith("issue close 8") for c in calls)
    assert sum(c.startswith("issue create --label harness --") for c in calls) == 1
    assert sum("--title Harness audit" in c for c in calls) == 1


if __name__ == "__main__":
    test_issue_sync_closes_resolved_keeps_open_and_creates_new()
    print("caught  test_issue_sync_closes_resolved_keeps_open_and_creates_new")
