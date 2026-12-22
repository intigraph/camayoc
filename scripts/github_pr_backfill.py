"""Rehearse a pinned GitHub graph export in a fresh private Quipu child."""
import argparse
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import time
from urllib.parse import urlencode

from pyoxigraph import Literal, NamedNode, RdfFormat, parse

from github_ingress import node_name
import github_pr_index

NAME = "camayoc_github_open_pr_states"
MANIFEST = Path(__file__).resolve().parents[1] / "queries" / (NAME + ".json")
COLUMNS = "pr number at kind head draft".split()
TYPE = NamedNode("http://www.w3.org/1999/02/22-rdf-syntax-ns#type")
PENDING = "githubPendingPRActivity"
READY = "githubPRIndexReady"
WINNER = "githubLatestPRActivity"
MEMBER = "githubOpenPRSlot"
FIELDS = {key: "githubOpen" + ("PR" if key == "pr" else key.title()) for key in COLUMNS}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate JSON key")
    return result


def instant(value):
    match = re.fullmatch(r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-5][0-9]:[0-5][0-9])"
                         r"(?:\.([0-9]+))?(Z|[+-](?:0[0-9]|1[0-3]):[0-5][0-9]|[+-]14:00)", value)
    require(match and match[3] != "-00:00", "invalid zoned instant")
    whole = datetime.fromisoformat(match[1] + match[3].replace("Z", "+00:00"))
    return whole.astimezone(timezone.utc), (match[2] or "").rstrip("0")


def iri(node):
    require(isinstance(node, NamedNode), "expected IRI")
    return github_pr_index.iri(node.value)


def scalar(term, kind):
    require(isinstance(term, Literal) and
            term.datatype.value == "http://www.w3.org/2001/XMLSchema#" + kind, "wrong RDF type")
    if kind == "integer":
        return int(term.value)
    if kind == "boolean":
        require(term.value in ("true", "false", "0", "1"), "invalid boolean")
        return term.value in ("true", "1")
    require(term.value.strip(), "empty field")
    return term.value


class Snapshot:
    def __init__(self, pin, data):
        require(set(pin) == {
            "namespace", "graph", "complete", "transaction", "export_sha256", "server_sha256",
            "manifests", "repositories", "triples", "activities", "prs", "pr_events",
        }, "unexpected or missing snapshot metadata")
        require(re.fullmatch("[a-f0-9]{64}", pin["server_sha256"]), "missing server pin")
        self.ns, self.graph = pin["namespace"], pin["graph"]
        ns = self.ns
        require(pin["complete"] is True and type(pin["transaction"]) is str and
                pin["transaction"].strip() and sha256(data).hexdigest() == pin["export_sha256"], "unconfirmed snapshot")
        manifests = {p.stem: p.read_bytes() for p in MANIFEST.parent.glob("camayoc_github_*.json")}
        require(len(manifests) == 5 and pin["manifests"] == {
            name: sha256(body).hexdigest() for name, body in manifests.items()}, "manifest pin mismatch")
        self.specs = {name: json.loads(body, object_pairs_hook=unique) for name, body in manifests.items()}
        spec = self.specs[NAME]
        require(spec["name"] == NAME and spec["template"].startswith(f"PREFIX aegis: <{ns}>")
                and spec["params"][1]["default"] == self.graph, "manifest scope mismatch")
        self.repos = pin["repositories"]
        require(type(self.repos) is list and self.repos and len(set(self.repos)) == len(self.repos),
                "invalid repository list")
        facts = defaultdict(lambda: defaultdict(set))
        count = 0
        for q in parse(input=data, format=RdfFormat.N_TRIPLES):
            facts[q.subject][q.predicate].add(q.object)
            count += 1

        def check_count(key, actual):
            require(type(pin[key]) is int and pin[key] == actual, "snapshot count mismatch")

        check_count("triples", count)

        def g(key):
            return NamedNode(ns + key)

        def one(subject, key):
            values = facts[subject].get(g(key), ())
            require(len(values) == 1, "missing or conflicting " + key)
            return next(iter(values))

        def subjects(kind):
            return {s for s, fields in facts.items() if g(kind) in fields.get(TYPE, ())}

        repos = subjects("GitHubRepository")
        prs = subjects("GitHubPullRequest")
        activities = subjects("GitHubActivity")
        require(repos == set(map(NamedNode, self.repos)) and not repos & prs and
                not activities & (repos | prs), "identity conflict")
        require({s for s in facts if g("githubEventKind") in facts[s]} == activities,
                "incomplete activity identity")
        check_count("activities", len(activities))
        check_count("prs", len(prs))
        for subject in repos | prs:
            iri(subject)
            node = scalar(one(subject, "githubNodeId"), "string")
            require(subject == g(node_name(node)), "node IRI mismatch")
        self.seed = []
        identities = {}
        numbers = set()
        for pr in sorted(prs, key=lambda node: node.value):
            repo = one(pr, "inGitHubRepository")
            number = scalar(one(pr, "githubNumber"), "integer")
            require(repo in repos and number > 0 and (repo, number) not in numbers, "PR conflict")
            numbers.add((repo, number))
            identities[pr] = repo, number
            self.seed.append((2, f"{iri(pr)} g:githubNumber {number} ; g:inGitHubRepository {iri(repo)} ."))

        self.events = []
        winners = {}
        for a in sorted(activities, key=lambda node: node.value):
            kind = scalar(one(a, "githubEventKind"), "string")
            if not kind.startswith("pull_request."):
                continue
            key = scalar(one(a, "githubActivityKey"), "string")
            require(re.fullmatch("[0-9a-f]{64}", key) and a == g("github.activity." + key[:32]),
                    "activity IRI mismatch")
            require(re.fullmatch(r"pull_request\.[a-z0-9_]+", kind), "invalid kind")
            pr = one(a, "aboutGitHubEntity")
            repo = one(a, "inGitHubRepository")
            require(pr in identities and identities[pr][0] == repo, "activity conflict")
            state = scalar(one(a, "githubState"), "string")
            require(state in ("open", "closed"), "invalid state")
            if kind in ("pull_request.opened", "pull_request.reopened", "pull_request.closed"):
                require(state == ("closed" if kind == "pull_request.closed" else "open"), "action conflict")
            if g("githubMerged") in facts[a]:
                require(not scalar(one(a, "githubMerged"), "boolean") or state == "closed",
                        "merged open PR")
            at = one(a, "occurredAt")
            stamp = scalar(at, "string")
            rank = instant(stamp), a.value
            row = dict(pr=pr.value, number=identities[pr][1], at=stamp, kind=kind)
            extra = []
            for key, field, dtype in (("head", "commitSha", "string"), ("draft", "githubDraft", "boolean")):
                if g(field) in facts[a]:
                    term = one(a, field)
                    row[key] = scalar(term, dtype)
                    if key == "head":
                        require(re.fullmatch("[0-9a-f]{40}", row[key]), "invalid head")
                    extra.append(f" ; g:{field} {term}")
            self.seed.append((6 + len(extra), f"""{iri(repo)} g:{PENDING} {iri(a)} .
                {iri(a)} g:inGitHubRepository {iri(repo)} ; g:aboutGitHubEntity {iri(pr)} ;
                g:githubState "{state}" ; g:githubEventKind "{kind}" ; g:occurredAt {at}{"".join(extra)} ."""))
            self.events.append((repo.value, pr.value, a.value, state))
            if pr not in winners or rank > winners[pr][0]:
                winners[pr] = rank, state, row
        check_count("pr_events", len(self.events))
        require(winners.keys() == prs, "PR without history")
        self.expected = {key: [] for key in (READY, PENDING, WINNER, MEMBER, *FIELDS.values())}
        self.rows = {r: [] for r in self.repos}
        for pr, ((_, activity), state, row) in winners.items():
            repo = identities[pr][0].value
            slot = ns + "github.pr-index." + sha256((repo + "\0" + pr.value).encode()).hexdigest()
            self.expected[WINNER].append(dict(s=slot, o=activity))
            if state == "open":
                self.rows[repo].append(row)
                self.expected[MEMBER].append(dict(s=repo, o=slot))
                for key, value in row.items():
                    self.expected[FIELDS[key]].append(dict(s=slot, o=value))
        for rows in self.rows.values():
            rows.sort(key=lambda row: row["number"])


@contextmanager
def private_server(binary, digest, ns):
    """One persistent connection to a verified Linux child, with no reconnect."""
    with tempfile.TemporaryDirectory(dir=".") as directory:
        root = Path(directory).resolve()
        exe = root / "quipu-server"
        exe.write_bytes(binary.read_bytes())
        require(sha256(exe.read_bytes()).hexdigest() == digest, "server pin mismatch")
        exe.chmod(0o700)
        (root / ".bobbin").mkdir()
        (root / ".bobbin/config.toml").write_text(
            f"[quipu]\nbase_ns = {json.dumps(ns)}\n[quipu.embedding]\nauto_embed = false\n")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            host, port = sock.getsockname()
        http = HTTPConnection(host, port, timeout=15)
        log = root / "server.log"
        with log.open("w") as out:
            child = subprocess.Popen([exe, "--db", root / "store.db", "--bind", f"{host}:{port}"],
                                     cwd=root, env={"HOME": str(root),
                                                    "XDG_DATA_HOME": str(root), "RAYON_NUM_THREADS": "2",
                                                    "TOKIO_WORKER_THREADS": "2"},
                                     stdout=out, stderr=out)
        try:
            for _ in range(100):
                require(child.poll() is None, "server exited")
                try:
                    http.connect()
                    break
                except ConnectionRefusedError:
                    time.sleep(.05)
            require(http.sock is not None, "server unavailable")
            http.auto_open = False
            local = http.sock.getsockname()[1]
            # Verify the accepted socket before sending any data, even on a port race.
            for _ in range(50):
                sockets = {p.readlink().name for p in Path(f"/proc/{child.pid}/fd").iterdir()
                           if p.is_symlink()}
                if any(f[1:4] == [f"0100007F:{port:04X}", f"0100007F:{local:04X}", "01"]
                       and f"socket:[{f[9]}]" in sockets
                       for f in map(str.split, Path("/proc/net/tcp").read_text().splitlines()[1:])):
                    break
                time.sleep(.02)
            else:
                raise ValueError("unverified private server")

            def post(path, body):
                form = path == "/update"
                payload = urlencode(body) if form else json.dumps(body)
                mime = "application/x-www-form-urlencoded" if form else "application/json"
                http.request("POST", path, payload, {"Content-Type": mime, "X-Quipu-Client": "agent-adhoc"})
                response = http.getresponse()
                require(response.status == 200, "request refused")
                result = json.loads(response.read(), object_pairs_hook=unique)
                require(isinstance(result, dict) and "error" not in result and
                        result.get("truncated", False) is False and result.get("conforms", True) is True,
                        "uncertain response")
                return result

            yield post, log
        finally:
            http.close()
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
                raise


def write(post, graph, update, added, removed):
    result = post("/update", dict(actor="fixture", source="fixture", update=update))
    a, r, tx = result["asserted"], result["retracted"], result["tx"]
    require(type(a) is type(r) is int and a in added and r in removed, "unexpected write counts")
    if a or r:
        require(type(tx) is int and tx > 0 and result["graphs"] == [
            dict(graph=graph, asserted=a, retracted=r, tx=tx)], "unconfirmed graph write")
    else:
        require(tx is None and result["graphs"] == [], "ambiguous no-op")


def insert(post, snap, data, count):
    write(post, snap.graph, f"PREFIX g: <{snap.ns}> INSERT DATA {{ GRAPH <{snap.graph}> {{ {data} }} }}",
          [count], [0])


def replay(post, snap):
    for event in snap.events:
        advance, ack = github_pr_index.updates(snap.ns, snap.graph, *event)
        write(post, snap.graph, advance, range(9), range(9))
        write(post, snap.graph, ack, [0], [0, 1])


def check_rows(result, columns, expected, *, ordered):
    def encode(row):
        return json.dumps(row, sort_keys=True)

    rows = result["rows"]
    require(result["truncated"] is False and type(result["count"]) is int and
            result["count"] == len(rows) == len(expected), "incomplete response")
    if ordered:
        require(result["query"] == NAME and result["columns"] == columns and
                not any(row.get("number") == -1 for row in rows) and
                encode(rows) == encode(expected), "ordered reader mismatch")
    else:
        require(result["variables"] == columns and
                sorted(map(encode, rows)) == sorted(map(encode, expected)), "projection mismatch")


def qualify(post, snap, log):
    for key, expected in snap.expected.items():
        query = (f"SELECT ?s ?o (isIRI(?s) AS ?subject) (isIRI(?o) AS ?object) WHERE {{ "
                 f"GRAPH <{snap.graph}> {{ ?s <{snap.ns}{key}> ?o }} }}")
        resource = key in (WINNER, MEMBER, FIELDS["pr"])
        typed = [dict(row, subject=True, object=resource) for row in expected]
        check_rows(post("/query", {"query": query}), ["s", "o", "subject", "object"], typed, ordered=False)
    insert(post, snap, " ".join(f"<{r}> g:{READY} true ." for r in snap.repos), len(snap.repos))
    for repo, rows in snap.rows.items():
        for mode in ("cold", "warm", "explicit"):
            params = {"repo": repo}
            if mode == "explicit":
                params["githubGraph"] = snap.graph
            with log.open() as stream:
                stream.seek(0, 2)
                start = time.perf_counter()
                result = post("/ask", {"name": NAME, "params": params})
                ms = (time.perf_counter() - start) * 1000
                check_rows(result, COLUMNS, rows, ordered=True)
                events = [json.loads(line) for line in stream if line.startswith("{")]
            done, = [e for e in events if e.get("event") == "request_complete" and e["path"] == "/ask"]
            peak = done["request_peak_alloc_bytes"]
            require(type(peak) is int and peak > 0, "missing allocation evidence")
            print(f"{mode} rows={len(rows)} truncated=false ms={ms:.2f} peak_bytes={peak}")


def prepare(post, snap):
    created = post("/graph/create", {"graph": snap.graph})
    require(created["created"] is True and created["graph"] == snap.graph, "expected fresh graph")
    for name, spec in snap.specs.items():
        loaded = post("/queries", spec)
        require(loaded == {"loaded": name, "params": len(spec["params"])}, "manifest load failed")
    catalog = post("/ask", {"name": "list"})
    require(catalog["truncated"] is False, "incomplete query catalog")
    for name, spec in snap.specs.items():
        served, = [q for q in catalog["queries"] if q["name"] == name]
        expected = [{"default": None, **param} for param in spec["params"]]
        require(served["source"] == "stored" and served["params"] == expected, "parameter mismatch")
    for count, part in snap.seed:
        insert(post, snap, part, count)


def run(pin_bytes, digest, export, server):
    require(sha256(pin_bytes).hexdigest() == digest, "untrusted pin")
    pin = json.loads(pin_bytes, object_pairs_hook=unique)
    snap = Snapshot(pin, export)
    with private_server(server, pin["server_sha256"], snap.ns) as (post, log):
        prepare(post, snap)
        start = time.perf_counter()
        replay(post, snap)
        print(f"events={len(snap.events)} replay_ms={(time.perf_counter()-start)*1000:.2f}")
        qualify(post, snap, log)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pin", type=Path)
    parser.add_argument("digest")
    parser.add_argument("export", type=Path)
    parser.add_argument("server", type=Path)
    args = parser.parse_args()
    run(args.pin.read_bytes(), args.digest, args.export.read_bytes(), args.server)
