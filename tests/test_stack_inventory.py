"""Stack inventory: the shapes, the requirement producer and stack_install_gap.

The query runs on rdflib and, where QUIPU_REPORT_BIN is set, on Quipu's own
engine over the same facts, and both must give the same rows. Every reason has
a seeded positive, and a current pair is the control that must not appear.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import forge_provider  # noqa: E402
import stack_requirements as sr  # noqa: E402
from quipu_bin_guard import (  # noqa: E402
    QUIPU_GITHUB_SERVER, QUIPU_REPORT, requires_quipu_github_server, requires_quipu_report)
from rdflib_guard import HAVE_RDFLIB, requires_rdflib  # noqa: E402

if HAVE_RDFLIB:
    import rdflib
try:
    import pyshacl
except ImportError:  # pragma: no cover
    pyshacl = None

PROFILE = ROOT / "vendor/quechua/installed-software"
SHAPES = PROFILE / "shapes.ttl"
QUERY = ROOT / "queries/stack_install_gap.json"
INVENTORY = "urn:example:graph:stack"
NS = "https://example.org/stack/"
QUECHUA = "https://w3id.org/intigraph/quechua/ns#"
HEADER = """@prefix q: <https://w3id.org/intigraph/quechua/ns#> .
@prefix schema: <https://schema.org/> .
@prefix prov: <http://www.w3.org/ns/prov#> .
@prefix qp: <https://w3id.org/intigraph/quipu/ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
"""
SINCE = "2026-12-23T00:00:00Z"
FRESH, STALE = "2026-12-23T06:00:00Z", "2026-12-20T06:00:00Z"
REQUIRED = "2026-12-10T00:00:00Z"
PATH = "/usr/local/bin:/opt/bin:/usr/bin:/bin"


def record(member="tool", released="1.10.0", pin=None, roles=("workstation",), at=REQUIRED):
    release = {"version": released, "at": at, "url": f"https://example.org/{member}/{released}"}
    pinned = {"version": pin, "at": at, "commit": "c" * 40, "file": "pins.toml"} if pin else None
    return sr.requirement(member, {"program": member, "roles": list(roles)}, release, pinned,
                          "2026-01-01T00:00:00Z", "https://example.org/installer")


def requirements(*records):
    return sr.turtle(list(records), NS)


def roles(**hosts):
    return "".join(f'<{NS}host/{h}> q:stackRole "{r}" .\n' for h, r in hosts.items())


def reports(host, *seen, member="tool", search=PATH):
    """Fluent observations as Quipu's native writer stores them.

    A copy is on the searched PATH when its folder is one of the PATH's entries.

    Each report is (tx, as_of, [(version or None, path), ...]), and may end with
    the time Quipu received it: as_of when left out, no recordedOn when None.
    """
    pair = f"{NS}installation/{host}/{member}"
    out = [f"""<{pair}> a q:HostProgramPair ; rdfs:label "{member} on {host}" ;
    q:installHost <{NS}host/{host}> ; q:installMember <{NS}member/{member}> .
<{pair}/fluent> a qp:Fluent ; qp:slotSubject <{pair}> ; qp:slotPredicate q:installState ;
    qp:inGraph <{INVENTORY}> ; qp:propertyShape q:InstallStateFluent ; qp:currentValuePolicy "latest" .
"""]
    for tx, as_of, copies, *received in seen:
        received = received[0] if received else as_of
        state = f"{NS}state/{hashlib.sha256(repr((host, member, search, copies)).encode()).hexdigest()[:16]}"
        out.append(f'<{state}> a q:InstallState ; rdfs:label "state" ; q:searchedPath "{search}" ; '
                   f'q:copiesFound {len(copies)} .\n')
        order = 0
        for n, (version, path) in enumerate(copies, 1):
            on_path = path.rsplit("/", 1)[0] in search.split(":")
            order += on_path
            position = f"true ; q:pathOrder {order}" if on_path else "false"
            out.append(f'<{state}> q:installedCopy <{state}/{n}> .\n<{state}/{n}> a q:InstalledCopy ; '
                       f'q:installedPath "{path}" ; q:onSearchedPath {position} .\n')
            if version is not None:
                out.append(f'<{state}/{n}> schema:softwareVersion "{version}" .\n')
        out.append(f"""<{pair}/seen/{tx}> a qp:FluentObservation ; qp:forFluent <{pair}/fluent> ; qp:originTx {tx} ;
    qp:writer <urn:example:reporter> ; qp:asOf "{as_of}"^^xsd:dateTime ;
    qp:observationValue <{state}> .
""")
        if received is not None:
            out.append(f'<{pair}/seen/{tx}> qp:recordedOn "{received}"^^xsd:dateTime .\n')
    return "".join(out)


BIN = "/usr/local/bin/tool"
OFF = "/home/ci/.local/bin/tool"  # not in PATH
FIXTURE = HEADER + requirements(record(pin="1.9.0", released="1.10.0")) + roles(
    current="workstation", behind="workstation", ahead="workstation", missing="workstation",
    twice="workstation", silent="workstation", stale="workstation", unread="workstation",
    dev="workstation", history="workstation", bystander="other") + "".join([
        reports("current", (1, FRESH, [("1.9.0", BIN)])),
        # 1.10.0 > 1.9.0 and 1.8.12 < 1.9.0 hold as numbers, not as text.
        reports("behind", (2, FRESH, [("1.8.12", BIN)])),
        reports("ahead", (3, FRESH, [("1.10.0", BIN)])),
        reports("missing", (4, FRESH, [])),
        reports("twice", (5, FRESH, [("1.9.0", BIN), ("1.2.0", "/opt/bin/tool")])),
        reports("stale", (6, STALE, [("1.9.0", BIN)])),
        reports("unread", (7, FRESH, [(None, BIN)])),
        reports("dev", (8, FRESH, [("main-a9fbca5", BIN)])),
        # An upgrade, reported with a lagging clock: source order decides.
        reports("history", (9, "2026-12-23T05:00:00Z", [("1.8.0", BIN)]),
                (10, "2026-12-23T04:00:00Z", [("1.9.0", BIN)])),
    ])


# The four results of one look, for one program on five hosts of one role.
RESULTS = {"found": [("1.9.0", BIN)], "found-old": [("1.8.0", BIN)], "off": [("1.9.0", OFF)], "absent": []}
RESULT_REASONS = {("found-old", "behind"): "gap", ("off", "off_path"): "gap", ("absent", "missing"): "gap",
                  ("silent", "not_reported"): "unknown"}  # "found" is current: no row


def results(as_of=FRESH):
    hosts = roles(**dict.fromkeys([*RESULTS, "silent"], "workstation"))
    return HEADER + requirements(record(pin="1.9.0")) + hosts + "".join(
        reports(host, (n, as_of, copies)) for n, (host, copies) in enumerate(RESULTS.items(), 1))


def rendered(since=SINCE):
    template = json.loads(QUERY.read_text())["template"]
    return template.replace("{inventory}", INVENTORY).replace("{reported_since}", since)


def zulu(value):
    """Both paths go through rdflib, which respells a zone; compare instants."""
    return str(value).replace("+00:00", "Z")


def by_rdflib(turtle, since=SINCE):
    logging.getLogger("rdflib.term").setLevel(logging.CRITICAL)  # the malformed-instant case
    dataset = rdflib.Dataset()
    dataset.graph(rdflib.URIRef("urn:quipu:graph:root"))
    dataset.graph(rdflib.URIRef(INVENTORY)).parse(data=turtle, format="turtle")
    with patch("rdflib.plugins.sparql.SPARQL_LOAD_GRAPHS", False):
        result = dataset.query(rendered(since))
        rows = [{str(n): v for n, v in zip(result.vars, row) if v is not None} for row in result]
    return [{n: zulu(v) for n, v in row.items()} for row in rows]


def by_quipu(turtle, since=SINCE):
    """Quipu refuses fluent records from anything but its native writer, so the
    engine check moves the fluent terms to a stand-in namespace on both sides.
    Needs the 0.16.1 CLI: 0.14.1 compares dateTime values as text."""
    turtle, query = (text.replace("https://w3id.org/intigraph/quipu/ns#", "urn:example:fluent:")
                     for text in (turtle, rendered(since)))
    data = rdflib.Graph().parse(data=turtle, format="turtle").serialize(format="nt").encode()
    with tempfile.TemporaryDirectory() as tmp:
        facts, db = Path(tmp) / "facts.nt", str(Path(tmp) / "t.db")
        facts.write_bytes(data)
        count = sum(1 for line in data.splitlines() if line.strip())
        subprocess.run([str(QUIPU_REPORT), "ingest", str(facts), "--graph", INVENTORY, "--timestamp", FRESH,
                        "--declare-count", str(count), "--declare-sha256", hashlib.sha256(data).hexdigest(),
                        "--format", "nt", "--db", db], check=True, capture_output=True, text=True)
        out = subprocess.run([str(QUIPU_REPORT), "read", query, "--db", db],
                             check=True, capture_output=True, text=True).stdout.splitlines()
    names = out[0].split("\t")
    rows = [dict(zip(names, line.split("\t"))) for line in out[2:] if "\t" in line]
    # The CLI prints a term as "text"^^<type>, a bare IRI, or (unbound).
    return [{n: re.sub(r'^"(.*)"(\^\^\S+)?$', r"\1", zulu(v)) for n, v in row.items() if v != "(unbound)"}
            for row in rows]


def keyed(rows):
    return {(r["host"].rsplit("/", 1)[-1], r["reason"]): r for r in rows}


@requires_rdflib
class Gap(unittest.TestCase):
    run_query = staticmethod(by_rdflib)

    @classmethod
    def setUpClass(cls):
        cls.rows = keyed(cls.run_query(FIXTURE))

    def test_each_reason_and_only_those(self):
        self.assertEqual({k: r["status"] for k, r in self.rows.items()}, {
            ("behind", "behind"): "gap", ("ahead", "ahead"): "gap", ("missing", "missing"): "gap",
            ("twice", "duplicate"): "gap", ("silent", "not_reported"): "unknown",
            ("stale", "not_reported"): "unknown", ("unread", "version_unknown"): "unknown",
            ("dev", "version_unknown"): "unknown"})

    def test_a_row_says_what_where_and_who(self):
        row = self.rows["behind", "behind"]
        self.assertEqual((row["installed"], row["path"], row["required"], row["released"], row["reporter"]),
                         ("1.8.12", BIN, "1.9.0", "1.10.0", "urn:example:reporter"))
        self.assertEqual(row["member"], NS + "member/tool")
        self.assertEqual(self.rows["twice", "duplicate"]["path"], "/opt/bin/tool")

    def test_stale_report_keeps_its_last_known_state(self):
        row = self.rows["stale", "not_reported"]
        self.assertEqual((row["installed"], row["reportedAt"], row["since"]), ("1.9.0", STALE, STALE))
        self.assertNotIn("since", self.rows["silent", "not_reported"])

    def test_since_is_when_both_sides_of_the_gap_held(self):
        # Installed state seen after the requirement began, and before it.
        self.assertEqual(self.rows["behind", "behind"]["since"], FRESH)
        early = HEADER + requirements(record()) + roles(box="workstation") + reports(
            "box", (1, "2026-12-01T00:00:00Z", [("1.9.0", BIN)]), (2, FRESH, [("1.9.0", BIN)]))
        self.assertEqual(keyed(self.run_query(early))["box", "behind"]["since"], REQUIRED)

    def test_since_is_bounded_by_the_receipt_and_does_not_reset(self):
        future, early, later = "2030-01-01T00:00:00Z", "2026-12-23T02:00:00Z", "2026-12-23T09:00:00Z"
        old, twice = [("1.9.0", BIN)], [("1.10.0", BIN), ("1.2.0", "/opt/bin/tool")]
        ahead = (1, future, old, FRESH)
        cases = {  # requirement start, reports, reason, since
            "clock ahead": (REQUIRED, [ahead], "behind", FRESH),
            "clock ahead, same state again": (
                REQUIRED, [ahead, (2, "2030-01-02T00:00:00Z", old, later)], "behind", FRESH),
            "clock corrected, same state again": (REQUIRED, [ahead, (2, later, old, later)], "behind", FRESH),
            "earlier valid observation": (REQUIRED, [(1, early, old, FRESH), (2, future, old, later)], "behind", early),
            "required after the receipt": (later, [ahead], "behind", later),
            "extra copy, whatever is required": (later, [(1, future, twice, FRESH)], "duplicate", FRESH),
        }
        for name, (required, seen, reason, since) in cases.items():
            with self.subTest(name):
                rows = self.run_query(HEADER + requirements(record(at=required)) + roles(box="workstation")
                                      + reports("box", *seen))
                self.assertEqual([(r["reason"], r["since"]) for r in rows], [(reason, since)])

    def test_newest_requirement_is_in_force_and_no_pin_means_the_release(self):
        two = HEADER + requirements(record(released="1.9.0"), record(released="1.10.0", at="2026-12-11T00:00:00Z"))
        rows = keyed(self.run_query(two + roles(box="workstation") + reports("box", (1, FRESH, [("1.9.0", BIN)]))))
        self.assertEqual({k: r["required"] for k, r in rows.items()}, {("box", "behind"): "1.10.0"})

    def test_nothing_to_compare_is_a_row_not_an_empty_answer(self):
        for facts in (requirements(record()), roles(box="workstation"),
                      requirements(record()) + roles(box="other")):
            rows = self.run_query(HEADER + facts)
            self.assertEqual([(r["status"], r["reason"]) for r in rows], [("unknown", "nothing_to_compare")])

    def test_a_replaced_requirement_does_not_count_as_something_to_compare(self):
        later, box = "2026-12-11T00:00:00Z", roles(box="workstation")
        old = record(released="1.9.0")
        self.assertEqual([r["reason"] for r in self.run_query(HEADER + requirements(old) + box)], ["not_reported"])
        # The same member no longer needs this role: by a later record, and by the
        # record that wins the tie at the same instant.
        ties = [record(released="1.9.0", at=later), record(released="1.9.0", at=later, roles=("server",))]
        names = {r["roles"][0]: re.search(r"<(\S+)> a q:SoftwareRequirement", requirements(r))[1] for r in ties}
        self.assertEqual({"workstation", "server"}, set(names))
        cases = {"later": requirements(old, record(released="1.10.0", at=later, roles=("server",))) + box,
                 "tie": requirements(*ties) + roles(box=min(names, key=names.get))}
        for name, facts in cases.items():
            with self.subTest(name):
                rows = self.run_query(HEADER + facts)
                self.assertEqual([(r["status"], r["reason"]) for r in rows], [("unknown", "nothing_to_compare")])

    def test_all_current_is_empty(self):
        self.assertEqual(self.run_query(HEADER + requirements(record()) + roles(box="workstation")
                                        + reports("box", (1, FRESH, [("1.10.0", BIN)]))), [])

    def test_current_needs_a_fresh_observation_and_a_fresh_receipt(self):
        future = "2030-01-01T00:00:00Z"
        cases = {  # as_of, received, reasons, since
            "both fresh": (FRESH, FRESH, [], None),
            "both on the boundary": (SINCE, SINCE, [], None),
            "clock ahead, received in time": (future, FRESH, [], None),
            "clock ahead, then silent": (future, STALE, ["not_reported"], STALE),
            "old observation, received late": (STALE, FRESH, ["not_reported"], STALE),
            "both stale": (STALE, STALE, ["not_reported"], STALE),
            "no receipt": (FRESH, None, ["not_reported"], None),
            "stale in another zone": ("2026-12-23T01:00:00+02:00", FRESH, ["not_reported"], None),
        }
        for name, (as_of, received, reasons, since) in cases.items():
            with self.subTest(name):
                rows = self.run_query(HEADER + requirements(record()) + roles(box="workstation") + reports(
                    "box", (1, as_of, [("1.10.0", BIN)], received)))
                self.assertEqual([r["reason"] for r in rows], reasons)
                if since:
                    self.assertEqual((rows[0]["status"], rows[0]["installed"], rows[0]["since"]),
                                     ("unknown", "1.10.0", since))

    def box(self, *reported, released="1.9.0", since=SINCE):
        return self.run_query(HEADER + requirements(record(released=released)) + roles(box="workstation")
                              + "".join(reported), since)

    def test_the_four_results_side_by_side(self):
        rows = self.run_query(results())
        self.assertEqual(len(rows), 4)
        rows = keyed(rows)
        self.assertEqual({k: r["status"] for k, r in rows.items()}, RESULT_REASONS)
        shown = {host: tuple(r.get(n) for n in ("installed", "path", "onPath", "searchedPath"))
                 for (host, _), r in rows.items()}
        self.assertEqual(shown, {
            "found-old": ("1.8.0", BIN, "true", PATH), "off": ("1.9.0", OFF, "false", PATH),
            "absent": (None, None, None, PATH), "silent": (None, None, None, None)})

    def test_a_program_the_scheduled_job_could_not_find_for_19_days(self):
        search = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
        copy, first = "/home/ci/.local/bin/tambo", "2026-12-04T06:00:00Z"
        facts = HEADER + requirements(record("tambo", released="0.9.0", at="2026-12-01T00:00:00Z")) + roles(
            box="workstation")
        seen = [(1, first, [("0.9.0", copy)]), (2, FRESH, [("0.9.0", copy)])]
        [row] = self.run_query(facts + reports("box", *seen, member="tambo", search=search))
        self.assertEqual({n: row[n] for n in ("status", "reason", "installed", "path", "onPath", "searchedPath", "since")},
                         {"status": "gap", "reason": "off_path", "installed": "0.9.0", "path": copy,
                          "onPath": "false", "searchedPath": search, "since": first})
        # Control: the same copy and version, with its folder on the job's PATH.
        self.assertEqual(self.run_query(facts + reports(
            "box", *seen, member="tambo", search="/home/ci/.local/bin:" + search)), [])

    def test_a_copy_outside_the_path_changes_nothing_beside_one_on_it(self):
        extra = "/opt/bin/tool"
        cases = {  # copies, [(reason, path)]
            "good copy runs, old one outside": ([("1.9.0", BIN), ("1.2.0", OFF)], []),
            "outside copy listed first": ([("1.2.0", OFF), ("1.9.0", BIN)], []),
            "old copy runs, good one outside": ([("1.9.0", OFF), ("1.8.0", BIN)], [("behind", BIN)]),
            "unread copy runs, good one outside": ([("1.9.0", OFF), (None, BIN)], [("version_unknown", BIN)]),
            "a true duplicate, and one outside": (
                [("1.9.0", BIN), ("1.2.0", extra), ("1.3.0", OFF)], [("duplicate", extra)]),
        }
        for name, (copies, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual([(r["reason"], r["path"]) for r in self.box(reports("box", (1, FRESH, copies)))],
                                 expected)
                stale = self.box(reports("box", (1, STALE, copies)))
                self.assertEqual([(r["reason"], r["path"], r["onPath"]) for r in stale], [("not_reported", BIN, "true")])

    def test_off_path_needs_no_version_and_shows_every_copy(self):
        other = "/home/ci/bin/tool"
        rows = self.box(reports("box", (1, FRESH, [(None, OFF), ("main-a9fbca5", other)])))
        self.assertEqual([(r["status"], r["reason"], r["path"], r.get("installed")) for r in rows],
                         [("gap", "off_path", OFF, None), ("gap", "off_path", other, "main-a9fbca5")])

    def test_the_searched_path_is_kept_exactly_and_its_order_counts(self):
        # An empty entry, a repeat, a literal ~ and a space all stay as they were.
        odd = "/usr/bin::~/bin:/opt/my tools/bin:/usr/bin"
        [row] = self.box(reports("box", (1, FRESH, []), search=odd))
        self.assertEqual((row["reason"], row["searchedPath"]), ("missing", odd))
        one, two = "/usr/bin:/bin", "/bin:/usr/bin"
        later = "2026-12-23T07:00:00Z"
        first, second = (reports("box", (n, at, [("1.9.0", OFF)]), search=s)
                         for n, at, s in ((1, FRESH, one), (2, later, two)))
        # The other order is another state, with its own beginning.
        self.assertEqual([(r["searchedPath"], r["since"]) for r in self.box(first)], [(one, FRESH)])
        self.assertEqual([(r["searchedPath"], r["since"]) for r in self.box(first, second)], [(two, later)])

    def test_each_result_goes_stale_after_the_interval_and_keeps_its_last_state(self):
        now = datetime(2026, 12, 23, 7, tzinfo=timezone.utc)
        since = f"{now - timedelta(hours=1):%Y-%m-%dT%H:%M:%SZ}"
        for name, age, fresh in (("just before", 3599, True), ("at", 3600, True), ("just after", 3601, False)):
            with self.subTest(name):
                as_of = f"{now - timedelta(seconds=age):%Y-%m-%dT%H:%M:%SZ}"
                rows = keyed(self.run_query(results(as_of), since))
                if fresh:
                    self.assertEqual({k: r["status"] for k, r in rows.items()}, RESULT_REASONS)
                    continue
                self.assertEqual({k: r["status"] for k, r in rows.items()},
                                 {(host, "not_reported"): "unknown" for host in [*RESULTS, "silent"]})
                last = {host: tuple(r.get(n) for n in ("installed", "path", "onPath", "searchedPath", "reportedAt"))
                        for (host, _), r in rows.items()}
                self.assertEqual(last, {
                    "found": ("1.9.0", BIN, "true", PATH, as_of), "found-old": ("1.8.0", BIN, "true", PATH, as_of),
                    "off": ("1.9.0", OFF, "false", PATH, as_of), "absent": (None, None, None, PATH, as_of),
                    "silent": (None,) * 5})

    def test_a_fresh_report_after_a_stale_one_decides_again(self):
        for name, copies in RESULTS.items():
            with self.subTest(name):
                stale = (1, STALE, copies)
                self.assertEqual([r["reason"] for r in self.box(reports("box", stale))], ["not_reported"])
                expected = {"found": [], "found-old": ["behind"], "off": ["off_path"], "absent": ["missing"]}[name]
                rows = self.box(reports("box", stale, (2, FRESH, copies)))
                self.assertEqual([r["reason"] for r in rows], expected)
                # The state held all along, so its age does not restart.
                self.assertEqual([r["since"] for r in rows], [STALE for _ in expected])
                # And a repaired host is current again.
                self.assertEqual(self.box(reports("box", stale, (2, FRESH, [("1.9.0", BIN)]))), [])

    def test_a_malformed_interval_never_reads_as_current(self):
        facts = HEADER + requirements(record()) + roles(box="workstation") + reports(
            "box", (1, FRESH, [("1.10.0", BIN)]))
        self.assertEqual([r["reason"] for r in self.run_query(facts, "yesterday")], ["not_reported"])


@requires_quipu_report
@requires_rdflib
class GapOnQuipu(Gap):
    run_query = staticmethod(by_quipu)


@requires_quipu_github_server
class NativeFluent(unittest.TestCase):
    """The declared fluent against Quipu's own writer, and the stored query after it."""

    TOKEN, WRITER = "test-token-" + "0" * 32, "https://example.org/reporter/box"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.url = f"http://127.0.0.1:{probe.getsockname()[1]}"
        (root / "crew.json").write_text(json.dumps({"version": 1, "credentials": [{
            "credential_id": "reporter", "principal": self.WRITER, "audience": "quipu",
            "token_sha256": hashlib.sha256(self.TOKEN.encode()).hexdigest()}]}))
        (root / ".bobbin").mkdir()
        (root / ".bobbin/config.toml").write_text(
            f'[quipu.server]\nauth_token = "operator-{"1" * 32}"\ncrew_credentials_file = "{root}/crew.json"\n')
        log = (root / "server.log").open("wb")
        self.addCleanup(log.close)
        server = subprocess.Popen([str(QUIPU_GITHUB_SERVER), "--db", str(root / "t.db"), "--bind", self.url[7:]],
                                  cwd=root, stdout=log, stderr=log)
        self.addCleanup(server.wait)
        self.addCleanup(server.kill)
        for _ in range(300):
            try:
                urllib.request.urlopen(self.url + "/health", timeout=1).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            self.fail((root / "server.log").read_text()[-2000:])

    def post(self, route, body):
        request = urllib.request.Request(self.url + route, json.dumps(body).encode(), {
            "Content-Type": "application/json", "Authorization": f"Bearer {self.TOKEN}"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            raise AssertionError(f"{route}: HTTP {error.code} {error.read().decode()[:600]}") from None

    def load(self, *versions, extra=""):
        self.post("/graph/create", {"graph": INVENTORY})
        for name, path in (("quipu-fluents-v1", ROOT / "tests/fixtures/quipu-fluents-v1.ttl"),
                           ("camayoc-stack-inventory", SHAPES)):
            self.post("/shapes", {"action": "load", "name": name, "turtle": path.read_text()})
        # Everything but the fluent records is an ordinary governed write.
        pair = f"{NS}installation/box/tool"
        facts = HEADER + requirements(record(pin="1.9.0")) + roles(box="workstation") + f"""
<{NS}host/box> rdfs:label "box" .
<{pair}> a q:HostProgramPair ; rdfs:label "tool on box" ;
    q:installHost <{NS}host/box> ; q:installMember <{NS}member/tool> .
""" + "".join(f"""<{NS}state/{v}> a q:InstallState ; rdfs:label "tool {v}" ; q:copiesFound 1 ;
    q:searchedPath "{PATH}" ; q:installedCopy <{NS}state/{v}/1> .
<{NS}state/{v}/1> a q:InstalledCopy ; schema:softwareVersion "{v}" ;
    q:installedPath "{BIN}" ; q:onSearchedPath true ; q:pathOrder 1 .
""" for v in versions) + extra
        self.post("/knot", {"turtle": facts, "graph": INVENTORY, "actor": "test", "source": "test"})
        self.post("/queries", json.loads(QUERY.read_text()))

    def rows(self, since=SINCE):
        return self.post("/ask", {"name": "stack_install_gap",
                                  "params": {"inventory": INVENTORY, "reported_since": since}})["rows"]

    def gap(self, since=SINCE):
        return [(r["reason"], r.get("installed"), r.get("reporter")) for r in self.rows(since)]

    def report(self, n, version, **fields):
        pair = f"{NS}installation/box/tool"
        body = {"graph": INVENTORY, "fluent": f"{pair}/fluent", "event": f"{pair}/seen/{n}", "subject": pair,
                "predicate": QUECHUA + "installState", "property_shape": QUECHUA + "InstallStateFluent",
                "as_of": FRESH, "value": {"Term": f"<{NS}state/{version}>"}} | fields
        return self.post("/fluent/observations", {k: v for k, v in body.items() if v is not None})

    def test_observations_drive_the_gap(self):
        self.load("1.8.0", "1.9.0")
        self.assertEqual(self.gap(), [("not_reported", None, None)])
        self.report(1, "1.8.0")
        self.assertEqual(self.gap(), [("behind", "1.8.0", self.WRITER)])
        self.report(2, "1.9.0")
        self.assertEqual(self.gap(), [])

    def test_a_copy_outside_the_searched_path_is_accepted_and_shown(self):
        copy = f"<{NS}state/off/1> a q:InstalledCopy ; schema:softwareVersion \"1.9.0\" ; q:installedPath \"{OFF}\""
        state = f"""<{NS}state/off> a q:InstallState ; rdfs:label "tool off PATH" ; q:copiesFound 1 ;
    q:searchedPath "{PATH}" ; q:installedCopy <{NS}state/off/1> .
"""
        self.load(extra=f"{state}{copy} ; q:onSearchedPath false .\n")
        self.report(1, "off")
        [row] = self.rows()
        self.assertEqual([row[n] for n in ("status", "reason", "installed", "path", "searchedPath")],
                         ["gap", "off_path", "1.9.0", OFF, PATH])
        self.assertIn(row["onPath"], (False, "false"))
        # Quipu's own shapes gate refuses what the declaration forbids.
        good = (state + copy).replace("state/off", "state/bad")
        broken = {"no word on the PATH": " .", "outside, with a position": " ; q:onSearchedPath false ; q:pathOrder 1 .",
                  "on it, without a position": " ; q:onSearchedPath true .",
                  "no searched PATH": " ; q:onSearchedPath false ."}
        for name, end in broken.items():
            facts = good.replace(f'q:searchedPath "{PATH}" ; ', "") if name == "no searched PATH" else good
            with self.subTest(name):
                answer = self.post("/knot", {"turtle": HEADER + facts + end, "graph": INVENTORY,
                                             "actor": "test", "source": "test"})
                self.assertIs(answer["conforms"], False)

    def test_a_gap_reported_with_a_fast_clock_starts_at_its_first_receipt(self):
        self.load("1.8.0")
        starts = []
        for n in (1, 2):
            self.report(n, "1.8.0", as_of=f"2030-01-0{n}T00:00:00Z")
            received = datetime.now(timezone.utc)
            [row] = self.rows()
            self.assertEqual(row["reason"], "behind")
            starts.append(datetime.fromisoformat(
                re.search(r"\d{4}-[\d:T.Z+-]+", str(row["since"]))[0].replace("Z", "+00:00")))
            self.assertLessEqual(starts[0], received)
            time.sleep(1.1)  # receipts have a resolution of one second
        self.assertEqual(starts[0], starts[1])

    def test_quipu_dates_the_receipt_and_a_future_report_goes_stale(self):
        self.load("1.9.0")
        # The reporter can neither leave out its own time nor choose the receipt.
        for refused in ({"as_of": None}, {"recordedOn": "2030-01-01T00:00:00Z"}, {"recorded_on": "2030-01-01T00:00:00Z"}):
            with self.subTest(refused), self.assertRaisesRegex(AssertionError, "HTTP 4"):
                self.report(1, "1.9.0", **refused)
        self.assertEqual(self.gap(), [("not_reported", None, None)])
        before = datetime.now(timezone.utc) - timedelta(seconds=1)
        self.report(1, "1.9.0", as_of="2030-01-01T00:00:00Z")
        after = datetime.now(timezone.utc) + timedelta(seconds=1)
        rows = self.post("/query", {"query": "SELECT ?at FROM <" + INVENTORY + "> WHERE { "
                                             "?seen <https://w3id.org/intigraph/quipu/ns#recordedOn> ?at }"})["rows"]
        [received] = [datetime.fromisoformat(re.search(r"\d{4}-[\d:T.Z+-]+", str(r["at"]))[0].replace("Z", "+00:00"))
                      for r in rows]
        self.assertTrue(before <= received <= after, received)
        self.assertEqual(self.gap(f"{before:%Y-%m-%dT%H:%M:%SZ}"), [])
        # The host says nothing more, and an hour passes.
        self.assertEqual(self.gap(f"{after + timedelta(hours=1):%Y-%m-%dT%H:%M:%SZ}"),
                         [("not_reported", "1.9.0", self.WRITER)])


@requires_rdflib
@unittest.skipUnless(pyshacl, "pyshacl not installed")
class Shapes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shapes = rdflib.Graph().parse(SHAPES)

    def conforms(self, turtle):
        data = rdflib.Graph().parse(data=turtle, format="turtle")
        return pyshacl.validate(data, shacl_graph=self.shapes)[0]

    def test_fixture_conforms(self):
        self.assertTrue(self.conforms(FIXTURE))
        self.assertTrue(self.conforms(results()))

    def test_each_break_is_refused(self):
        required = HEADER + requirements(record(pin="1.9.0"))
        reported = HEADER + requirements(record()) + reports("box", (1, FRESH, [("1.9.0", BIN)]))
        empty = HEADER + requirements(record()) + reports("box", (1, FRESH, []))
        outside = HEADER + requirements(record()) + reports("box", (1, FRESH, [("1.9.0", OFF)]))
        searched = f'q:searchedPath "{PATH}" ; '
        cases = {
            "tag instead of version": (required, 'releasedVersion "1.10.0"', 'releasedVersion "v1.10.0"'),
            "loose pin": (required, 'reviewedPin "1.9.0"', 'reviewedPin "latest"'),
            "no role": (required, 'q:requiredOnRole "workstation" ;', ""),
            "naive instant": (required, f'requiredFrom "{REQUIRED}"', 'requiredFrom "2026-12-10T00:00:00"'),
            "inferred": (required, 'sourceKind "observed"', 'sourceKind "inferred"'),
            "no source": (required, "prov:wasDerivedFrom", "rdfs:seeAlso"),
            "copy without a path": (reported, f'q:installedPath "{BIN}" ;', ""),
            "copies found but none listed": (empty, "copiesFound 0", "copiesFound 2"),
            "copy listed but none found": (reported, "copiesFound 1", "copiesFound 0"),
            "no count": (empty, "; q:copiesFound 0", ""),
            "copy found, PATH not said": (reported, searched, ""),
            "nothing found, PATH not said": (empty, searched, ""),
            "empty PATH": (empty, searched, 'q:searchedPath "" ; '),
            "two orders in one state": (empty, searched, searched + 'q:searchedPath "/bin:/usr/bin" ; '),
            "PATH as a list of IRIs": (empty, searched, "q:searchedPath <file:///usr/bin> ; "),
            "on the PATH without a position": (reported, "true ; q:pathOrder 1", "true"),
            "on the PATH at position zero": (reported, "pathOrder 1", "pathOrder 0"),
            "outside the PATH with a position": (outside, "q:onSearchedPath false", "q:onSearchedPath false ; q:pathOrder 1"),
            "position, but PATH not said": (reported, "q:onSearchedPath true ; ", ""),
            "neither on nor outside": (outside, "; q:onSearchedPath false", ""),
            "both on and outside": (reported, "onSearchedPath true", "onSearchedPath true, false"),
            "on the PATH as text": (outside, "onSearchedPath false", 'onSearchedPath "no"'),
            "pair without a member": (reported, f"q:installMember <{NS}member/tool> .", "rdfs:seeAlso <urn:example:other> ."),
            "pair without a host": (reported, f"q:installHost <{NS}host/box> ;", ""),
        }
        for name, (good, old, new) in cases.items():
            with self.subTest(name):
                self.assertTrue(self.conforms(good))
                self.assertIn(old, good)
                self.assertFalse(self.conforms(good.replace(old, new)))

    def test_no_rdfs_domain(self):
        self.assertFalse(list(self.shapes.triples((None, rdflib.RDFS.domain, None))))


class InstalledSoftwareProfile(unittest.TestCase):
    def test_release_files_match_pin(self):
        pin = json.loads((PROFILE / "pin.json").read_text())
        self.assertEqual([f["file"] for f in pin["files"]], ["iri-map.json", "shapes.ttl", "vocabulary.ttl"])
        for entry in pin["files"]:
            with self.subTest(name=entry["file"]):
                self.assertEqual(hashlib.sha256((PROFILE / entry["file"]).read_bytes()).hexdigest(), entry["sha256"])

    def test_stack_resources_use_release_names(self):
        mapping = json.loads((PROFILE / "iri-map.json").read_text())
        self.assertEqual(len(mapping), 31)
        resources = json.loads((ROOT / "camayoc_cli/data/init-resources.json").read_text())
        self.assertFalse((ROOT / "shapes/stack-inventory.shapes.ttl").exists())
        self.assertEqual(resources["queries/stack_install_gap.json"], QUERY.read_text())
        for name in ("shapes.ttl", "vocabulary.ttl"):
            self.assertEqual((ROOT / "camayoc_cli/data" / f"installed-software.{name}").read_bytes(),
                             (PROFILE / name).read_bytes())
        texts = [SHAPES.read_text(), (PROFILE / "vocabulary.ttl").read_text(),
                 QUERY.read_text(), FIXTURE, results(), sr.MEMBERS.read_text(),
                 (ROOT / "scripts/stack_requirements.py").read_text(),
                 (ROOT / "scripts/coverage_tables.py").read_text(),
                 (ROOT / "docs/design/stack-inventory.md").read_text(),
                 (ROOT / "competency/stack-inventory.md").read_text()]
        text = "\n".join(texts)
        self.assertNotIn("https://scbrown.github.io/quechua/ns#", text)
        for old, new in mapping.items():
            with self.subTest(term=new):
                self.assertNotIn(old, text)
                local = old.rsplit("/", 1)[1]
                if local != "sourceKind":  # other slices in coverage_tables.py keep their own
                    self.assertNotIn("aegis:" + local, text)
                if not new.endswith("#" + local):  # the name itself changed, not only its namespace
                    self.assertNotRegex(text, rf"\b{local}\b")
                name = new.replace(QUECHUA, "q:").replace("https://schema.org/", "schema:")
                self.assertRegex(text, re.escape(name) + r"\b")


class FakeForge(forge_provider.Forge):
    def __init__(self, **releases):
        self.releases = releases

    def latest_release(self, repo):
        tag = self.releases.get(repo.split("/")[1])
        return tag and {"tag": tag, "published_at": "2026-12-15T10:00:00+02:00", "url": f"https://example.org/{tag}"}

    def repository_url(self, repo):
        return f"https://example.org/{repo}"


class Producer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.git("init", "-q", "-b", "main")
        self.pins(1, tool="1.8.0", other="0.1.0")
        self.pins(2, tool="1.9.0", other="0.1.0")
        self.set_by = self.git("rev-parse", "HEAD").strip()
        self.pins(3, tool="1.9.0", other="0.2.0")  # moves the file, not this pin
        self.members = {"pin_repository": "example/installer", "reviewed_at": "2026-12-01T00:00:00Z", "members": {
            "tool": {"program": "tool", "repo": "example/tool", "tag": "tool-v{version}", "roles": ["workstation"],
                     "pin": {"file": "pins.toml", "table": "tool"}}}}

    def git(self, *args, date="2026-12-01T00:00:00+00:00"):
        env = {"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(self.repo), "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org", "GIT_COMMITTER_NAME": "t",
               "GIT_COMMITTER_EMAIL": "t@example.org", "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
        return subprocess.run(["git", "-C", str(self.repo), *args], env=env, check=True,
                              capture_output=True, text=True).stdout

    def pins(self, day, **versions):
        (self.repo / "pins.toml").write_text("".join(f'[{k}]\nversion = "{v}"\n' for k, v in versions.items()))
        self.git("add", ".")
        self.git("commit", "-qm", "pins", date=f"2026-12-0{day}T00:00:00+00:00")

    def collect(self, **releases):
        return sr.collect(self.members, self.repo, "main", FakeForge(**releases))

    def test_pin_is_dated_by_the_commit_that_set_it(self):
        [got] = self.collect(tool="tool-v1.10.0")
        self.assertEqual((got["pin"], got["released"], got["required_from"], got["sourced_at"]),
                         ("1.9.0", "1.10.0", "2026-12-02T00:00:00Z", "2026-12-15T08:00:00Z"))
        self.assertIn(f"https://example.org/example/installer/blob/{self.set_by}/pins.toml", got["sources"])

    def test_same_sources_give_the_same_bytes(self):
        first = sr.turtle(self.collect(tool="tool-v1.10.0"), NS)
        self.assertEqual(first, sr.turtle(self.collect(tool="tool-v1.10.0"), NS))
        self.assertNotEqual(first, sr.turtle(self.collect(tool="tool-v1.11.0"), NS))

    def test_unreadable_sources_refuse(self):
        for releases in ({}, {"tool": "v1.10.0"}, {"tool": "tool-v1.10.0-rc1"}):
            with self.subTest(releases=releases), self.assertRaises(sr.SourceError):
                self.collect(**releases)
        self.members["members"]["tool"]["pin"]["table"] = "absent"
        with self.assertRaises(sr.SourceError):
            self.collect(tool="tool-v1.10.0")

    def test_the_reviewed_map_types_no_version(self):
        reviewed = json.loads(sr.MEMBERS.read_text())
        self.assertIsNone(re.search(r"[0-9]+\.[0-9]+", json.dumps(reviewed["members"])))
        for name, member in reviewed["members"].items():
            with self.subTest(name):
                self.assertIn("{version}", member["tag"])
                self.assertTrue(member["program"] and member["roles"])


if __name__ == "__main__":
    unittest.main()
