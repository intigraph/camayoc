"""Our connector server against tsidp's real handlers, as three chat apps would use them.

run.sh builds the issuer and starts this file. Everything listens on loopback.
Public names are mapped to loopback addresses, and no vendor is contacted.
"""

import base64
import hashlib
import json
import secrets
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

SERVER = Path(__file__).resolve().parents[3] / "connector/core/server.py"
IDP_HOST = "idp.example.invalid"
ISSUER = f"https://{IDP_HOST}"
ORIGIN = "https://connector.example.invalid"
RESOURCE = f"{ORIGIN}/mcp"
OTHER = "https://other.example.invalid/mcp"
GRAPH = "urn:example:graph:memory"
OPERATOR = 9007199254740993  # 2**53 + 1: an ID read as a float would not match
STRANGER = 4242
FACT = "synthetic fact from the stub"
OPERATOR_NODE, STRANGER_NODE = "100.64.0.7", "100.64.0.8"

# Redirects, client authentication and scopes from ../issuer/clients.md (C4, C11, O4, O6, O12, G5, G7).
CLAUDE = "https://claude.ai/api/mcp/auth_callback"
CHATGPT = "https://chatgpt.com/connector/oauth/synthetic"
GEMINI = "https://oauth-redirect.googleusercontent.com/r/synthetic"
CLAUDE_SCOPE, CHATGPT_SCOPE = "offline_access", "openid email profile offline_access"

PATHS = {"Funnel": "funnel", "the tailnet": "node", "loopback": "loopback", "an address tsidp cannot name": "unknown"}


def require(condition, message):
    if not condition:
        raise SystemExit(f"probe: {message}")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)


def fetch(url, data=None, headers=None, method=None):
    request = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with HTTP.open(request, timeout=10) as reply:
            return reply.status, reply.headers, reply.read().decode()
    except urllib.error.HTTPError as reply:
        with reply:
            return reply.code, reply.headers, reply.read().decode()


class StubQuipu(BaseHTTPRequestHandler):
    calls = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.calls.append((self.path, body))
        reply = json.dumps({"results": [{"text": FACT}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def do_GET(self):
        self.calls.append((self.path, None))
        self.send_error(404)

    def log_message(self, *args):
        pass


class Issuer:
    """The tsidp process. `paths` maps a network path to its loopback address."""

    def __init__(self, binary):
        self.process = subprocess.Popen([binary, "-test.run=^TestConnectorIssuer$", "-test.timeout=5m"], text=True,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.paths = self.ask(Host=IDP_HOST, Operator=OPERATOR, Stranger=STRANGER)

    def ask(self, **command):
        self.process.stdin.write(json.dumps(command) + "\n")
        self.process.stdin.flush()
        return json.loads(self.process.stdout.readline())

    def grant(self, node, *resources):
        require(self.ask(Op="grant", Peer=node, Resources=resources) is True, "grant not changed")

    def expire(self, token):
        require(self.ask(Op="expire", Token=token) is True, "no such access token")

    def new_client(self, name, redirect):
        status, _, body = fetch(self.paths["loopback"] + "/clients/new",
                                urlencode({"name": name, "redirect_uri": redirect}).encode())
        require(status == 200, f"client not created: {status}")
        client = json.loads(body)
        return client["client_id"], client["client_secret"]

    def stop(self):
        self.process.kill()
        self.process.wait()


class Connector:
    """connector/core/server.py as its own process."""

    def __init__(self, issuer, quipu, home, client, *, clients, path="funnel", secret=None, subject=OPERATOR,
                 scope=""):
        secret_file = Path(home) / f"secret-{secrets.token_hex(4)}"
        secret_file.write_text(secret or client[1])
        self.process = subprocess.Popen([sys.executable, str(SERVER)], cwd=home, text=True, stderr=subprocess.PIPE, env={
            "HOME": home, "PYTHONDONTWRITEBYTECODE": "1", "QUIPU_SERVER": quipu,
            "CONNECTOR_RESOURCE": RESOURCE, "CONNECTOR_ISSUER": ISSUER,
            "CONNECTOR_INTROSPECTION_URL": issuer.paths[path] + "/introspect",
            "CONNECTOR_INTROSPECTION_CLIENT_ID": client[0],
            "CONNECTOR_INTROSPECTION_SECRET_FILE": str(secret_file),
            "CONNECTOR_CLIENTS": ",".join(clients), "CONNECTOR_SCOPE": scope,
            "CONNECTOR_SUBJECTS": f"{subject}=Operator", "CONNECTOR_READ_GRAPHS": GRAPH, "CONNECTOR_PORT": "0"})
        line = self.process.stderr.readline()
        require("camayoc connector on http://" in line, f"connector did not start: {line}")
        self.url = line.split()[-1]

    def post(self, method, token=None, params=None, path="/mcp", notify=False):
        message = {"jsonrpc": "2.0", "method": method, "params": params or {}, **({} if notify else {"id": 1})}
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return fetch(self.url + path, json.dumps(message).encode(), headers)

    def stop(self):
        self.process.kill()
        self.process.wait()
        self.process.stderr.close()


class App:
    """One chat app: a static client, its redirect address and its token authentication."""

    def __init__(self, issuer, name, redirect, auth, scope=None):
        self.issuer, self.redirect, self.auth, self.scope = issuer, redirect, auth, scope
        self.client = issuer.new_client(name, redirect)

    def discover(self, connector):
        """The 401, our resource metadata, then tsidp's metadata over Funnel."""
        status, headers, _ = connector.post("initialize")
        pointer = headers["WWW-Authenticate"].split('resource_metadata="')[1].split('"')[0]
        require(status == 401 and pointer.startswith(ORIGIN + "/"), "no usable challenge")
        for path in (urlsplit(pointer).path, urlsplit(pointer).path + "/mcp"):
            status, _, body = fetch(connector.url + path)
            metadata = json.loads(body)
            require(status == 200 and metadata["resource"] == RESOURCE, "wrong resource metadata")
            require(metadata["authorization_servers"] == [ISSUER], "wrong authorization server")
        for path in ("oauth-authorization-server", "openid-configuration"):
            status, _, body = fetch(f"{self.issuer.paths['funnel']}/.well-known/{path}")
            metadata = json.loads(body)
            require(status == 200 and metadata["issuer"] == ISSUER, "wrong issuer metadata")
            require("S256" in metadata["code_challenge_methods_supported"], "S256 not advertised")
            require(self.auth in metadata["token_endpoint_auth_methods_supported"], "client authentication not advertised")
            require(metadata["authorization_endpoint"] == f"{ISSUER}/authorize"
                    and metadata["token_endpoint"] == f"{ISSUER}/token", "wrong endpoints")
            require("registration_endpoint" not in metadata, "registration advertised over Funnel")

    def authorize(self, resource, browser="operator"):
        self.verifier, state = secrets.token_urlsafe(48), secrets.token_urlsafe(16)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest()).rstrip(b"=").decode()
        query = {"response_type": "code", "client_id": self.client[0], "redirect_uri": self.redirect, "state": state,
                 "code_challenge": challenge, "code_challenge_method": "S256"}
        if resource:
            query["resource"] = resource
        if self.scope:
            query["scope"] = self.scope
        status, headers, _ = fetch(f"{self.issuer.paths[browser]}/authorize?{urlencode(query)}")
        require(status == 302 and headers["Location"].startswith(self.redirect + "?"), f"authorize: {status}")
        reply = dict(parse_qsl(urlsplit(headers["Location"]).query))
        require(reply.get("state") == state and set(reply) == {"code", "state"}, "wrong redirect")
        return status, reply["code"]

    def token(self, resource=None, *, path="funnel", auth=None, client=None, **form):
        """A back-channel token request. Returns the status, then the tokens or the refusal."""
        headers = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
        name, secret = client or self.client
        if (auth or self.auth) == "client_secret_basic":
            headers["Authorization"] = "Basic " + base64.b64encode(f"{name}:{secret}".encode()).decode()
        else:
            form.update(client_id=name, **({"client_secret": secret} if secret else {}))
        if resource:
            form["resource"] = resource
        status, _, body = fetch(self.issuer.paths[path] + "/token", urlencode(form).encode(), headers)
        body = json.loads(body)
        if status == 200:
            return status, body
        require(set(body) == {"error", "error_description"}, f"a refusal holds more than the error: {sorted(body)}")
        return status, f"{body['error']} - {body['error_description']}"

    def refusal_format(self):
        """How tsidp labels a refusal, with and without an Accept header for JSON."""
        url, form = self.issuer.paths["funnel"] + "/token", b"grant_type=refresh_token&refresh_token=unknown"
        for headers, start in (({"Accept": "application/json"}, "{"), ({}, "Error 400: invalid_grant - ")):
            status, reply, body = fetch(url, form, headers)
            require(status == 400 and body.startswith(start), "unexpected refusal body")
            require(reply["Content-Type"].startswith("text/plain"), "unexpected refusal type")

    def sign_in(self, at_authorize=RESOURCE, at_token=RESOURCE, browser="operator"):
        authorized, code = self.authorize(at_authorize, browser)
        return authorized, *self.token(at_token, **self.exchange(code))

    def exchange(self, code):
        return {"grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect,
                "code_verifier": self.verifier}

    def refresh(self, tokens, resource=None):
        return self.token(resource, grant_type="refresh_token", refresh_token=tokens["refresh_token"])


class Table:
    def __init__(self):
        self.rows, self.clients, self.wrong = [], [], []

    def row(self, case, authorize, token, mcp, reads, answer, expected):
        observed = (authorize, token, mcp, reads, answer)
        self.rows.append((case, *("-" if value is None else str(value) for value in observed)))
        if observed != expected:
            self.wrong.append(f"{case}: expected {expected}, got {observed}")

    def show(self):
        print("| Case | `/authorize` | Token request | `/mcp` | Reads at Quipu | Answer |\n| --- | --- | --- | --- | --- | --- |")
        for row in self.rows:
            print("| " + " | ".join(row) + " |")
        print("\n| Token request | Client sends | In | " + " | ".join(f"Over {name}" for name in PATHS)
              + " | Reads at Quipu | Then the right secret |\n" + "| --- " * (len(PATHS) + 5) + "|")
        for row in self.clients:
            print("| " + " | ".join(row) + " |")


def session(connector, token, path="/mcp"):
    """initialize, tools/list and one read. Returns the common status, the reads that reached the stub, the answer."""
    before = len(StubQuipu.calls)
    replies = [connector.post("initialize", token, {"protocolVersion": "2025-06-18", "capabilities": {},
                                                    "clientInfo": {"name": "probe", "version": "0"}}, path),
               connector.post("tools/list", token, path=path),
               connector.post("tools/call", token, {"name": "quipu_search", "arguments": {"query": "synthetic"}}, path)]
    calls = StubQuipu.calls[before:]
    require(len({status for status, _, _ in replies}) == 1, "the three calls got different statuses")
    status, headers, _ = replies[0]
    bodies = [json.loads(body) for _, _, body in replies]
    if status == 200:
        require(connector.post("notifications/initialized", token, notify=True)[0] == 202, "notification refused")
        require(bodies[0]["result"]["serverInfo"]["name"] == "camayoc-connector", "wrong server")
        require("quipu_search" in {tool["name"] for tool in bodies[1]["result"]["tools"]}, "read tool missing")
        result = bodies[2]["result"]
        require(not result["isError"] and FACT in result["content"][0]["text"], "the read failed")
        require(all(route == "/search" and body["graphs"] == [GRAPH] for route, body in calls), "wrong read scope")
        return status, len(calls), "read works"
    if status == 503:
        require(bodies[0] == bodies[1] == bodies[2], "the three outage answers differ")
        for _, reply_headers, _ in replies:
            require(reply_headers.get("Retry-After"), "missing retry delay")
            require("WWW-Authenticate" not in reply_headers, "unexpected challenge during outage")
        return status, len(calls), bodies[0]["error"]
    if status in (401, 403):
        error = "invalid_token" if status == 401 else "insufficient_scope"
        require(headers["WWW-Authenticate"].startswith(
            f'Bearer resource_metadata="{ORIGIN}/.well-known/oauth-protected-resource", error="{error}"'), "wrong challenge")
        return status, len(calls), f"connector: {bodies[0]['error_description']}"
    return status, len(calls), f"connector: {bodies[0]['error']}"


WORKS = (200, 1, "read works")
NOT_FOR_US = (401, 0, "connector: the token is not for this resource")
INACTIVE = (401, 0, "connector: the token is not active")


def client_checks(connector, table, app, other):
    """Who may use a code or a refresh token at /token. Each attempt gets a new one, then repeats it with the right secret."""
    name, secret = app.client
    wrong = secret[:-1] + ("1" if secret[-1] == "0" else "0")  # the right length, and only the last character differs
    senders = (("Right secret", app.client, "200, read works", 1),
               ("**Wrong** secret", (name, wrong), "401 invalid_client", 0),
               ("Only its ID, no secret", (name, ""), "401 invalid_client", 0),
               ("ID and secret of another client", other.client, "400 invalid_client", 0))

    def attempt(**request):
        status, reply = app.token(RESOURCE, **request)
        return f"{status}, {session(connector, reply['access_token'])[2]}" if status == 200 else f"{status} {reply.split()[0]}"

    for request in ("Code exchange", "Refresh"):
        for sender, client, expected, reads in senders:
            for place, auth in (("Basic header", "client_secret_basic"), ("form", "client_secret_post")):
                answers, repeats, before = [], [], len(StubQuipu.calls)
                for path in PATHS.values():
                    if request == "Refresh":
                        form = {"grant_type": "refresh_token", "refresh_token": app.sign_in()[2]["refresh_token"]}
                    else:
                        form = app.exchange(app.authorize(RESOURCE)[1])
                    answers.append(attempt(path=path, auth=auth, client=client, **form))
                    repeats.append(attempt(path=path, auth=auth, **form))
                observed = (answers, len(StubQuipu.calls) - before, repeats)
                table.clients.append((request, sender, place, *answers, str(observed[1]), " / ".join(sorted(set(repeats)))))
                wanted = ([expected] * len(PATHS), reads * len(PATHS), ["400 invalid_grant"] * len(PATHS))
                if observed != wanted:
                    table.wrong.append(f"{request}, {sender}, {place}: expected {wanted}, got {observed}")


def probe(issuer, table, launch):
    claude = App(issuer, "claude", CLAUDE, "client_secret_basic", CLAUDE_SCOPE)
    claude_post = App(issuer, "claude-post", CLAUDE, "client_secret_post", CLAUDE_SCOPE)
    chatgpt = App(issuer, "chatgpt", CHATGPT, "client_secret_post", CHATGPT_SCOPE)
    chatgpt_basic = App(issuer, "chatgpt-basic", CHATGPT, "client_secret_basic", CHATGPT_SCOPE)
    gemini = App(issuer, "gemini", GEMINI, "client_secret_post")
    apps = (claude, claude_post, chatgpt, chatgpt_basic, gemini)

    def start(**how):
        return launch(clients=[app.client[0] for app in apps], **how)

    connector = start()

    def signed_in(case, app, expected, server=connector, **how):
        authorized, status, tokens = app.sign_in(**how)
        if status == 200:
            table.row(case, authorized, status, *session(server, tokens["access_token"]), (302, 200, *expected))
        else:
            table.row(case, authorized, status, None, 0, f"tsidp: {tokens}", (302, *expected))
        return tokens

    def refused(message):
        return 400, None, 0, f"tsidp: {message}"

    def refreshed(case, app, tokens, expected, resource=None):
        status, new = app.refresh(tokens, resource)
        if status == 200:
            require(new["refresh_token"] != tokens["refresh_token"], "refresh token not rotated")
            table.row(case, None, status, *session(connector, new["access_token"]), (None, 200, *expected))
        else:
            table.row(case, None, status, None, 0, f"tsidp: {new}", (None, *expected))
        return new

    issuer.grant(OPERATOR_NODE, RESOURCE)
    for app in apps:
        app.discover(connector)
    claude.refusal_format()

    good = signed_in("1 Claude, Basic secret", claude, WORKS)
    signed_in("1 Claude, secret in form", claude_post, WORKS)
    signed_in("1 ChatGPT, secret in form", chatgpt, WORKS)
    signed_in("1 ChatGPT, Basic secret", chatgpt_basic, WORKS)

    signed_in("2 Gemini, `resource` in both requests", gemini, WORKS)
    signed_in("2 Gemini, no `resource`", gemini, NOT_FOR_US, at_authorize=None, at_token=None)
    signed_in("2 Gemini, `resource` at `/authorize` only", gemini, NOT_FOR_US, at_token=None)

    variants = {"no path": ORIGIN, "only `/` as path": f"{ORIGIN}/", "`/mcp/`": f"{RESOURCE}/"}
    for name, value in variants.items():
        signed_in(f"3 `resource` with {name}", chatgpt, refused("invalid_request - invalid resource"),
                  at_authorize=value, at_token=value)
    issuer.grant(OPERATOR_NODE, RESOURCE, OTHER, *variants.values())
    for name, value in variants.items():
        signed_in(f"3 `resource` with {name}, and the grant lists it", chatgpt, NOT_FOR_US,
                  at_authorize=value, at_token=value)
    table.row("3 Good token, app calls `/mcp/`", None, None, *session(connector, good["access_token"], "/mcp/"),
              (None, None, 404, 0, "connector: not found"))

    signed_in("4 Token for another resource", claude, NOT_FOR_US, at_authorize=OTHER, at_token=OTHER)
    issuer.grant(OPERATOR_NODE, RESOURCE)
    signed_in("4 Unknown user without a grant", claude, refused("invalid_request - invalid resource"), browser="stranger")
    issuer.grant(STRANGER_NODE, RESOURCE)
    signed_in("4 Unknown user with a grant", claude,
              (403, 0, "connector: this account is not an operator of this connector"), browser="stranger")
    table.row("4 Made-up token", None, None, *session(connector, secrets.token_hex(32)), (None, None, *INACTIVE))
    for name, path in PATHS.items():
        control = start(path=path)
        table.row(f"4 Right introspection secret, over {name}", None, None, *session(control, good["access_token"]),
                  (None, None, *WORKS))
        wrong = start(path=path, secret="wrong")
        table.row(f"4 **Wrong** introspection secret, over {name}", None, None, *session(wrong, good["access_token"]),
                  (None, None, *(INACTIVE if path == "unknown" else WORKS)))

    client_checks(connector, table, claude, chatgpt)

    second = refreshed("5 Claude refreshes, with `resource`", claude, good, WORKS, RESOURCE)
    refreshed("5 The used refresh token again", claude, good, refused("invalid_grant - invalid refresh token"), RESOURCE)
    refreshed("5 ChatGPT refreshes, with `resource`", chatgpt, chatgpt.sign_in()[2], WORKS, RESOURCE)
    linked = refreshed("5 Gemini refreshes, without `resource`", gemini, gemini.sign_in()[2], WORKS)

    table.row("6 Access token before expiry", None, None, *session(connector, second["access_token"]), (None, None, *WORKS))
    issuer.expire(second["access_token"])
    table.row("6 The same token after expiry", None, None, *session(connector, second["access_token"]),
              (None, None, *INACTIVE))
    third = refreshed("6 Claude refreshes after that 401", claude, second, WORKS, RESOURCE)

    issuer.grant(OPERATOR_NODE)
    table.row("5 Grant removed, access token not expired", None, None, *session(connector, third["access_token"]),
              (None, None, *WORKS))
    refreshed("5 Grant removed, refresh without `resource`", gemini, linked,
              refused("invalid_grant - previously granted resources are no longer authorized"))
    refreshed("5 Grant removed, refresh with `resource`", claude, third,
              refused("invalid_request - resource validation failed"), RESOURCE)
    issuer.grant(OPERATOR_NODE, RESOURCE)
    refreshed("5 Grant restored, that refresh token again", claude, third,
              refused("invalid_grant - invalid refresh token"), RESOURCE)

    dropped = chatgpt.sign_in()[2]
    require(session(connector, dropped["access_token"]) == WORKS, "sign-in before deletion failed")
    status, _, _ = fetch(f"{issuer.paths['loopback']}/clients/{chatgpt.client[0]}", method="DELETE")
    require(status == 204, "client not deleted")
    table.row("5 Client deleted, access token not expired", None, None, *session(connector, dropped["access_token"]),
              (None, None, *INACTIVE))
    refreshed("5 Client deleted, refresh", chatgpt, dropped, refused("invalid_grant - invalid refresh token"))

    last = claude.sign_in()[2]
    payload = last["id_token"].split(".")[1]
    subject = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["sub"]
    require(subject == f"userid:{OPERATOR}", f"unexpected subject in the ID token: {subject}")
    prefixed = start(subject=subject)
    table.row("7 `CONNECTOR_SUBJECTS` holds `userid:<number>`", None, None, *session(prefixed, last["access_token"]),
              (None, None, 403, 0, "connector: this account is not an operator of this connector"))

    unlisted = App(issuer, "unlisted", CLAUDE, "client_secret_basic", CLAUDE_SCOPE)
    signed_in("8 An app that `CONNECTOR_CLIENTS` does not list", unlisted,
              (403, 0, "connector: this app is not allowed to use this connector"))
    no_scope = (403, 0, "connector: the token does not have the required scope")
    strict = start(scope="openid")
    signed_in("8 `CONNECTOR_SCOPE` is `openid`, Claude", claude, no_scope, strict)
    signed_in("8 `CONNECTOR_SCOPE` is `openid`, ChatGPT", chatgpt_basic, WORKS, strict)
    signed_in("8 `CONNECTOR_SCOPE` is `openid`, Gemini", gemini, WORKS, strict)

    require(session(connector, last["access_token"]) == WORKS, "sign-in before the stop failed")
    issuer.stop()
    table.row("4 Issuer stopped", None, None, *session(connector, last["access_token"]),
              (None, None, 503, 0, "Issuer unavailable. Please retry."))


def main():
    binary, home = sys.argv[1:]
    quipu = ThreadingHTTPServer(("127.0.0.1", 0), StubQuipu)
    threading.Thread(target=quipu.serve_forever, daemon=True).start()
    issuer, connectors, table = Issuer(binary), [], Table()

    def launch(**how):
        connectors.append(Connector(issuer, f"http://127.0.0.1:{quipu.server_port}", home, introspection, **how))
        return connectors[-1]

    try:
        introspection = issuer.new_client("introspection", "https://connector.example.invalid/unused")
        probe(issuer, table, launch)
    finally:
        for connector in connectors:
            connector.stop()
        issuer.stop()
        table.rows.sort(key=lambda row: row[0][0])
        table.show()
    for line in table.wrong:
        print(line, file=sys.stderr)
    return 1 if table.wrong else 0


if __name__ == "__main__":
    raise SystemExit(main())
