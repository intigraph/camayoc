"""Synthetic single-graph export and disposable replay."""
from hashlib import sha256
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

from test_github_queries import A, GRAPH, SERVER, _guard

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
try:
    import github_pr_backfill as lab
except ModuleNotFoundError as exc:
    if exc.name != "pyoxigraph":
        raise
    raise unittest.SkipTest("requires the review group") from exc

MANIFEST = lab.MANIFEST.read_bytes()
REPO = A + "github.R_kgDOR5YQYQ"
EMPTY = "urn:empty"


def fixture(size=1):
    triples = []

    def put(subject, predicate, value):
        key = lab.TYPE.value if predicate == "type" else A + predicate
        triples.append(f"<{subject}> <{key}> {value} .\n")

    def event(name, number, state, stamp, optional=False):
        a = "urn:event:" + name
        put(a, "type", f"<{A}GitHubActivity>")
        put(a, "inGitHubRepository", f"<{REPO}>")
        put(a, "aboutGitHubEntity", f"<urn:p:{number}>")
        put(a, "githubEventKind", '"pull_request.edited"')
        put(a, "githubState", f'"{state}"')
        put(a, "occurredAt", f'"2026-01-01T{stamp}"')
        if optional:
            put(a, "commitSha", '"latest"')
            put(a, "githubDraft", str(lab.Literal(False)))

    for repo in (REPO, EMPTY):
        put(repo, "type", f"<{A}GitHubRepository>")
    for n in range(size + 1):
        put(f"urn:p:{n}", "type", f"<{A}GitHubPullRequest>")
        put(f"urn:p:{n}", "inGitHubRepository", f"<{REPO}>")
        put(f"urn:p:{n}", "githubNumber", str(lab.Literal(n + 1)))
        event(str(n), n, "open", "01:00:00+01:00", True)
    event("close", 0, "closed", "00:00:00Z")
    event("reopen", 1, "open", "00:00:01Z")
    event("stale", 1, "closed", "00:00:00Z")
    data = "".join(triples).encode()
    pin = dict(namespace=A, graph=GRAPH, repositories=[REPO, EMPTY], complete=True,
               transaction="synthetic", triples=len(triples), activities=size+4, prs=size+1,
               pr_events=size+4, export_sha256=sha256(data).hexdigest(),
               manifest_sha256=sha256(MANIFEST).hexdigest())
    return pin, data


class Evidence(unittest.TestCase):
    def test_independent_order(self):
        snap = lab.Snapshot(*fixture(), MANIFEST)
        self.assertEqual(snap.rows[REPO], [dict(pr="urn:p:1", number=2, kind="pull_request.edited",
                                                at="2026-01-01T00:00:01Z")])
        self.assertEqual({r["o"] for r in snap.expected[lab.WINNER]},
                         {"urn:event:close", "urn:event:reopen"})
        self.assertGreater(lab.instant("2026-01-01T00:00:00.0000002Z"),
                           lab.instant("2026-01-01T01:00:00.0000001+01:00"))

    def test_pins_and_conflicts(self):
        pin, data = fixture()
        with self.assertRaises(ValueError):
            lab.run(b"{}", "", data, None)
        for key, bad in dict(complete=False, transaction="", triples=1, activities=2, prs=0,
                             pr_events=3, graph="urn:other", manifest_sha256="", export_sha256="",
                             repositories=[REPO]).items():
            with self.subTest(key=key), self.assertRaises(ValueError):
                lab.Snapshot(dict(pin, **{key: bad}), data, MANIFEST)
        for old, new in [(b'"open"', b'"unknown"'), (b'01:00:00+01:00', b'01:00:00'),
                         (b'+01:00', b'+15:00'), (b'"2"^^', b'"1"^^'),
                         (f'inGitHubRepository> <{REPO}>'.encode(), b'inGitHubRepository> <urn:empty>')]:
            bad = data.replace(old, new, 1)
            with self.subTest(old=old), self.assertRaises(ValueError):
                lab.Snapshot(dict(pin, export_sha256=sha256(bad).hexdigest()), bad, MANIFEST)
        for key, value in [("githubState", '"closed"'), ("occurredAt", '"2026-01-01T00:00:01Z"'),
                           ("githubDraft", str(lab.Literal(True))), ("commitSha", '"other"'),
                           ("githubMerged", str(lab.Literal(True)))]:
            bad = data + f"<urn:event:0> <{A}{key}> {value} .\n".encode()
            with self.subTest(key=key), self.assertRaises(ValueError):
                lab.Snapshot(dict(pin, triples=pin["triples"]+1, export_sha256=sha256(bad).hexdigest()),
                             bad, MANIFEST)

    def test_reader_refuses_partial_mixed_reordered_and_wrong_types(self):
        rows = lab.Snapshot(*fixture(2), MANIFEST).rows[REPO]
        good = dict(query=lab.NAME, columns=lab.COLUMNS, truncated=False, rows=rows, count=2)
        for change in (dict(rows=[dict(number=-1), rows[1]]), dict(rows=rows[::-1]),
                       dict(truncated=True), dict(columns=[]), dict(count=1),
                       dict(rows=[rows[0], dict(rows[1], draft=0)])):
            with self.assertRaises(ValueError):
                lab.check_rows(dict(good, **change), lab.COLUMNS, rows, ordered=True)

    def test_unconfirmed_write(self):
        post = Mock(return_value=dict(asserted=1, retracted=0, graphs=[], tx=1))
        with self.assertRaises(ValueError):
            lab.replay(post, lab.Snapshot(*fixture(), MANIFEST))
        post.assert_called_once()


@unittest.skipUnless(sys.platform == "linux", "requires Linux socket ownership evidence")
class Rehearsal(unittest.TestCase):
    def test_empty_and_unlimited(self):
        pin, data = fixture(102)
        server = Path(SERVER)
        raw = json.dumps(dict(pin, server_sha256=sha256(server.read_bytes()).hexdigest())).encode()
        lab.run(raw, sha256(raw).hexdigest(), data, server)

    def test_interruption_and_replay(self):
        snap = lab.Snapshot(*fixture(), MANIFEST)
        server = Path(SERVER)
        with lab.private_server(server, sha256(server.read_bytes()).hexdigest(), A) as (post, log):
            lab.prepare(post, snap)

            def lost_reply(path, body):
                post(path, body)
                raise TimeoutError

            with self.assertRaises(TimeoutError):
                lab.replay(lost_reply, snap)
            with self.assertRaises(ValueError):
                lab.qualify(post, snap, log)
            self.assertEqual(post("/ask", dict(name=lab.NAME, params={"repo": EMPTY}))["rows"],
                             [{"number": -1}])
            lab.replay(post, snap)
            lab.replay(post, snap)
            lab.qualify(post, snap, log)


Rehearsal = _guard(Rehearsal, SERVER, "QUIPU_GITHUB_SERVER_BIN", "quipu-server")
