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

MANIFESTS = {p.stem: sha256(p.read_bytes()).hexdigest()
             for p in lab.MANIFEST.parent.glob("camayoc_github_*.json")}
REPO = A + "github.R_kgDOR5YQYQ"
EMPTY = A + "github.R_empty"
PR = A + "github.PR_"


def activity(name):
    return A + "github.activity." + name.encode().hex().ljust(32, "0")


def fixture(size=1):
    triples = []

    def put(subject, predicate, value):
        key = lab.TYPE.value if predicate == "type" else A + predicate
        triples.append(f"<{subject}> <{key}> {value} .\n")

    def event(name, number, state, stamp, optional=False):
        a = activity(name)
        put(a, "githubActivityKey", f'"{a[-32:]}{"0"*32}"')
        put(a, "type", f"<{A}GitHubActivity>")
        put(a, "inGitHubRepository", f"<{REPO}>")
        put(a, "aboutGitHubEntity", f"<{PR}{number}>")
        put(a, "githubEventKind", '"pull_request.edited"')
        put(a, "githubState", f'"{state}"')
        put(a, "occurredAt", f'"2026-01-01T{stamp}"')
        if optional:
            put(a, "commitSha", '"' + "a"*40 + '"')
            put(a, "githubDraft", str(lab.Literal(False)))

    for repo in (REPO, EMPTY):
        put(repo, "githubNodeId", f'"{repo.split("github.")[1]}"')
        put(repo, "type", f"<{A}GitHubRepository>")
    for n in range(size + 1):
        put(f"{PR}{n}", "githubNodeId", f'"PR_{n}"')
        put(f"{PR}{n}", "type", f"<{A}GitHubPullRequest>")
        put(f"{PR}{n}", "inGitHubRepository", f"<{REPO}>")
        put(f"{PR}{n}", "githubNumber", str(lab.Literal(n + 1)))
        event(str(n), n, "open", "01:00:00+01:00", True)
    event("close", 0, "closed", "00:00:00Z")
    event("reopen", 1, "open", "00:00:01Z")
    event("stale", 1, "closed", "00:00:00Z")
    data = "".join(triples).encode()
    pin = dict(namespace=A, graph=GRAPH, repositories=[REPO, EMPTY], complete=True,
               transaction="synthetic", triples=len(triples), activities=size+4, prs=size+1,
               pr_events=size+4, export_sha256=sha256(data).hexdigest(),
               manifests=MANIFESTS, server_sha256="0"*64)
    return pin, data


class Evidence(unittest.TestCase):
    def test_independent_order(self):
        snap = lab.Snapshot(*fixture())
        self.assertEqual(snap.rows[REPO], [dict(pr=PR+"1", number=2, kind="pull_request.edited",
                                                at="2026-01-01T00:00:01Z")])
        self.assertEqual({r["o"] for r in snap.expected[lab.WINNER]},
                         {activity("close"), activity("reopen")})
        self.assertGreater(lab.instant("2026-01-01T00:00:00.0000002Z"),
                           lab.instant("2026-01-01T01:00:00.0000001+01:00"))

    def test_pins_and_conflicts(self):
        pin, data = fixture()
        with self.assertRaises(ValueError):
            lab.run(b"{}", "", data, None)
        for key, bad in dict(server_sha256="", target="http://example.invalid", complete=False, transaction="", triples=1, activities=2, prs=0,
                             pr_events=3, graph="urn:other", manifests={}, export_sha256="",
                             repositories=[REPO]).items():
            with self.subTest(key=key), self.assertRaises(ValueError):
                lab.Snapshot(dict(pin, **{key: bad}), data)
        for old, new in [(b'"PR_1"', b'"PR_0"'), (b'pull_request.edited', b'pull_request.closed'),
                         (b'"open"', b'"unknown"'), (b'01:00:00+01:00', b'01:00:00'),
                         (b'+01:00', b'+15:00'), (b'"2"^^', b'"1"^^'),
                         (f'inGitHubRepository> <{REPO}>'.encode(), f'inGitHubRepository> <{EMPTY}>'.encode())]:
            bad = data.replace(old, new, 1)
            with self.subTest(old=old), self.assertRaises(ValueError):
                lab.Snapshot(dict(pin, export_sha256=sha256(bad).hexdigest()), bad)
        for key, value in [("githubState", '"closed"'), ("occurredAt", '"2026-01-01T00:00:01Z"'),
                           ("githubDraft", str(lab.Literal(True))), ("commitSha", '"other"'),
                           ("githubMerged", str(lab.Literal(True)))]:
            bad = data + f"<{activity('0')}> <{A}{key}> {value} .\n".encode()
            with self.subTest(key=key), self.assertRaises(ValueError):
                lab.Snapshot(dict(pin, triples=pin["triples"]+1, export_sha256=sha256(bad).hexdigest()),
                             bad)

    def test_reader_refuses_partial_mixed_reordered_and_wrong_types(self):
        rows = lab.Snapshot(*fixture(2)).rows[REPO]
        good = dict(query=lab.NAME, columns=lab.COLUMNS, truncated=False, rows=rows, count=2)
        for change in (dict(rows=[dict(number=-1), rows[1]]), dict(rows=rows[::-1]),
                       dict(truncated=True), dict(columns=[]), dict(count=1),
                       dict(rows=[rows[0], dict(rows[1], draft=0)])):
            with self.assertRaises(ValueError):
                lab.check_rows(dict(good, **change), lab.COLUMNS, rows, ordered=True)

    def test_wrong_server_refused_before_launch(self):
        with self.assertRaisesRegex(ValueError, "server pin"):
            with lab.private_server(Path(__file__), "0"*64, A):
                self.fail("unexpected server")

    def test_corruption_blocks_readiness(self):
        snap = lab.Snapshot(*fixture())
        for broken in (lab.WINNER, lab.MEMBER, lab.PENDING, lab.FIELDS["head"], lab.FIELDS["draft"]):
            def read(path, body):
                self.assertEqual(path, "/query")
                key, = [k for k in snap.expected if f"<{A}{k}>" in body["query"]]
                rows = [dict(row, subject=True, object=key in (lab.WINNER, lab.MEMBER, lab.FIELDS["pr"]))
                        for row in snap.expected[key]]
                if key == broken:
                    if key == lab.WINNER:
                        rows = [r for r in rows if r["o"] != activity("close")]
                    elif key == lab.MEMBER:
                        rows *= 2
                    else:
                        rows.append(dict(s="urn:stale", o=True, subject=True, object=False))
                return dict(variables=["s", "o", "subject", "object"], rows=rows,
                            count=len(rows), truncated=False)

            with self.subTest(broken=broken), self.assertRaises(ValueError):
                lab.qualify(read, snap, None)

    def test_unconfirmed_write(self):
        post = Mock(return_value=dict(asserted=1, retracted=0, graphs=[], tx=1))
        with self.assertRaises(ValueError):
            lab.replay(post, lab.Snapshot(*fixture()))
        post.assert_called_once()


@unittest.skipUnless(sys.platform == "linux", "requires Linux socket ownership evidence")
class Rehearsal(unittest.TestCase):
    def test_empty_and_unlimited(self):
        pin, data = fixture(102)
        server = Path(SERVER)
        raw = json.dumps(dict(pin, server_sha256=sha256(server.read_bytes()).hexdigest())).encode()
        lab.run(raw, sha256(raw).hexdigest(), data, server)

    def test_interruption_and_replay(self):
        snap = lab.Snapshot(*fixture())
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
