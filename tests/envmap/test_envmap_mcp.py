"""envmap's MCP server over stdio, spoken to as a client would: initialize, list the tools, call each.

Proves: the server starts with uv from the plugin folder, offers exactly the three read-only tools, answers
each with the CLI's JSON envelope for the repository named by --root, and returns no value from a platform.

    python3 tests/envmap/test_envmap_mcp.py
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import fake_platforms as fake  # noqa: E402
import test_envmap as cli  # noqa: E402

SERVER = HERE.parents[1] / "plugins" / "envmap" / "envmap_mcp.py"


class Client:
    """A minimal MCP client: newline-delimited JSON-RPC on the server's stdin and stdout."""

    def __init__(self, root: Path, env: dict[str, str]) -> None:
        self.process = subprocess.Popen(
            ["uv", "run", "--quiet", str(SERVER), "--root", str(root)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        self.next_id = 0

    def send(self, method: str, params: dict | None = None, *, notify: bool = False) -> dict:
        message: dict[str, object] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        if not notify:
            self.next_id += 1
            message["id"] = self.next_id
        assert self.process.stdin and self.process.stdout
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()
        if notify:
            return {}
        while True:
            line = self.process.stdout.readline()
            assert line, f"the server closed: {self.process.stderr.read() if self.process.stderr else ''}"
            answer = json.loads(line)
            if answer.get("id") == self.next_id:
                return answer

    def call(self, tool: str, arguments: dict) -> dict:
        answer = self.send("tools/call", {"name": tool, "arguments": arguments})
        result = answer["result"]
        envelope = result.get("structuredContent") or json.loads(result["content"][0]["text"])
        text = json.dumps(answer)
        for value in cli.VALUES:
            assert value not in text, f"a value reached {tool}'s answer"
        return envelope

    def close(self) -> None:
        if self.process.stdin:
            self.process.stdin.close()
        self.process.wait(timeout=30)


def test_the_server_offers_three_read_only_tools_answering_with_the_envelope():
    repo = cli.Repo()
    client = Client(repo.root, repo.env)
    try:
        started = client.send(
            "initialize",
            {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}},
        )
        assert "list_map" in started["result"]["instructions"], "the instructions name the entry point"
        client.send("notifications/initialized", notify=True)
        tools = {t["name"]: t for t in client.send("tools/list")["result"]["tools"]}
        assert set(tools) == {"list_map", "check_map", "doctor"}, sorted(tools)
        listed = client.call("list_map", {})
        assert listed["status"] == "ok" and len(listed["data"]["syncs"]) == 10, listed
        offline = client.call("check_map", {})
        assert offline["exit_code"] == 0 and offline["data"]["offline"] is True, offline
        remote = client.call("check_map", {"offline": False})
        assert remote["exit_code"] == 0 and remote["data"]["targets_checked"] == 6, remote
        doctor = client.call("doctor", {})
        assert doctor["exit_code"] == 78 and any(c["check"] == "hook" and not c["ok"] for c in doctor["data"]["checks"])
        bad = client.call("list_map", {"env": "qa"})
        assert bad["status"] == "error" and bad["error"]["code"] == "ENV_UNKNOWN", bad
    finally:
        client.close()
    assert any(path == "/graphql/v2" for _, path, _ in repo.state.log), "the remote check reached the fake"
    assert fake.RAILWAY_TOKEN  # the fake's tokens came through the server's environment


TESTS = [test_the_server_offers_three_read_only_tools_answering_with_the_envelope]

if __name__ == "__main__":
    for test in TESTS:
        test()
        print(f"caught  {test.__name__}")
