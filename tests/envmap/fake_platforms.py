"""One HTTP server that answers as Railway's GraphQL API, Fly's Machines and deployments APIs, and Cloudflare's
Workers and Builds APIs, from state a test sets. envmap reaches it through ENVMAP_API_BASE.

Each route answers only what the real API documents (late 2026): Railway returns errors with HTTP 200 and an
errors list; Fly returns secrets as names and digests; Cloudflare returns secrets as names only and plain-text
bindings with their text. Every request is logged with its headers, so a test can see what was sent.
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

RAILWAY_TOKEN = "railway-account-token"
RAILWAY_PROJECT_TOKEN = "railway-project-token"
FLY_TOKEN = "fm2_flytoken0123456789"
CLOUDFLARE_TOKEN = "cloudflare-user-token"
PROJECT = "11111111-2222-3333-4444-555555555555"
ACCOUNT = "0123456789abcdef0123456789abcdef"
ENVS = {"staging": "env-stg", "production": "env-prd"}
SERVICES = {"web": "svc-web", "worker": "svc-wrk"}


@dataclass
class State:
    """What the platforms hold. Railway is keyed by (environment id, service id)."""

    railway_vars: dict[tuple[str, str], dict[str, str | None]] = field(default_factory=dict)
    railway_triggers: dict[tuple[str, str], list[str]] = field(default_factory=dict)
    fly_secrets: dict[str, list[str]] = field(default_factory=dict)
    fly_source: dict[str, dict[str, object]] = field(default_factory=dict)
    cf_secrets: dict[str, list[str]] = field(default_factory=dict)
    cf_plain: dict[str, dict[str, str]] = field(default_factory=dict)
    cf_branch: dict[str, str] = field(default_factory=dict)
    log: list[tuple[str, str, dict[str, str]]] = field(default_factory=list)


def _handler(state: State) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def reply(self, status: int, body: object) -> None:
            raw = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            state.log.append(("GET", self.path, dict(self.headers)))
            if self.path.startswith("/v1/apps/"):
                return self.fly_secrets()
            if self.path.startswith("/api/v1/apps/"):
                return self.fly_source()
            if self.path.startswith("/client/v4/"):
                return self.cloudflare()
            return self.reply(404, {"error": "no route"})

        def do_POST(self) -> None:
            size = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(size) or b"{}")
            state.log.append(("POST", self.path, dict(self.headers)))
            if self.path != "/graphql/v2":
                return self.reply(404, {"error": "no route"})
            return self.railway(body["query"], body.get("variables", {}))

        def railway(self, query: str, variables: dict[str, str]) -> None:
            authorized = self.headers.get("Authorization") == f"Bearer {RAILWAY_TOKEN}" or self.headers.get(
                "Project-Access-Token"
            ) == RAILWAY_PROJECT_TOKEN
            if not authorized:
                return self.reply(200, {"data": None, "errors": [{"message": "Not Authorized"}]})
            if "project(id" in query:
                if variables["id"] != PROJECT:
                    return self.reply(200, {"data": None, "errors": [{"message": "Project not found"}]})
                edges = lambda names: {"edges": [{"node": {"id": i, "name": n}} for n, i in names.items()]}  # noqa: E731
                return self.reply(200, {"data": {"project": {"services": edges(SERVICES), "environments": edges(ENVS)}}})
            key = (variables["e"], variables["s"])
            triggers = [{"node": {"branch": b, "repository": "acme/app"}} for b in state.railway_triggers.get(key, [])]
            data = {"variables": state.railway_vars.get(key, {}), "deploymentTriggers": {"edges": triggers}}
            return self.reply(200, {"data": data})

        def fly_ok(self) -> bool:
            if self.headers.get("Authorization") != f"FlyV1 {FLY_TOKEN}":
                self.reply(401, {"error": "unauthorized"})
                return False
            return True

        def fly_secrets(self) -> None:
            app = self.path.split("/")[3]
            if not self.fly_ok():
                return None
            if app not in state.fly_secrets:
                return self.reply(404, {"error": "app not found"})
            rows = [{"name": n, "digest": "34422fcd98e40287", "created_at": "2026-11-01T00:00:00Z"} for n in state.fly_secrets[app]]
            return self.reply(200, {"secrets": rows})

        def fly_source(self) -> None:
            app = self.path.split("/")[4]
            if not self.fly_ok():
                return None
            if app not in state.fly_source:
                return self.reply(404, {"error": "no deployment source"})
            return self.reply(200, {"data": {"repository": "acme/app", **state.fly_source[app]}})

        def cloudflare(self) -> None:
            if self.headers.get("Authorization") != f"Bearer {CLOUDFLARE_TOKEN}":
                return self.reply(403, {"success": False, "errors": [{"code": 10000, "message": "Authentication error"}]})
            path = self.path.removeprefix(f"/client/v4/accounts/{ACCOUNT}")
            found = re.fullmatch(r"/workers/scripts/([^/]+)/(secrets|settings)", path)
            if found:
                script, what = found.groups()
                if script not in state.cf_secrets:
                    return self.reply(404, {"success": False, "errors": [{"code": 10007, "message": "script not found"}]})
                if what == "secrets":
                    result: object = [{"name": n, "type": "secret_text"} for n in state.cf_secrets[script]]
                else:
                    plain = [{"type": "plain_text", "name": n, "text": v} for n, v in state.cf_plain.get(script, {}).items()]
                    secret = [{"type": "secret_text", "name": n} for n in state.cf_secrets[script]]
                    result = {"bindings": [*plain, *secret, {"type": "kv_namespace", "name": "CACHE", "namespace_id": "x"}]}
                return self.reply(200, {"success": True, "errors": [], "result": result})
            if path == "/workers/scripts":
                rows = [{"id": s, "tag": f"tag-{s}"} for s in state.cf_secrets]
                return self.reply(200, {"success": True, "result": rows})
            build = re.fullmatch(r"/builds/workers/tag-([^/]+)", path)
            if build and build.group(1) in state.cf_branch:
                repo = {"branch": state.cf_branch[build.group(1)], "repo_name": "app", "provider_type": "github"}
                return self.reply(200, {"success": True, "result": {"git_repository": repo}})
            return self.reply(404, {"success": False, "errors": [{"code": 404, "message": "not found"}]})

    return Handler


def serve(state: State) -> tuple[ThreadingHTTPServer, str]:
    """Start the server on a free port; returns it and its base URL."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"
