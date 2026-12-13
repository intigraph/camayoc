"""Host-local graph adapter, ported from lifegraph (schema/data kept separate)."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
RDFS_LABEL = "http://www.w3.org/2000/01/rdf-schema#label"
XSD = "http://www.w3.org/2001/XMLSchema#"
QP = os.environ.get("LIFEGRAPH_QP", "quipu")


class Refused(Exception):
    pass


# ---------- N-Triples ----------

_NT = re.compile(r'^<([^>]*)>\s+<([^>]*)>\s+(.*?)\s*\.\s*$')
_ESC = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r", "\t": "\\t"}


def lit(value: str, datatype: str | None = None) -> str:
    body = "".join(_ESC.get(c, c) for c in value)
    return f'"{body}"' + (f"^^<{datatype}>" if datatype else "")


def unlit(obj: str) -> str:
    """Human view of an object term."""
    if obj.startswith("<"):
        return obj[1:-1]
    m = re.match(r'^"((?:[^"\\]|\\.)*)"', obj, re.S)
    if not m:
        return obj
    return re.sub(r"\\(.)", lambda k: {"n": "\n", "t": "\t", "r": "\r"}.get(k.group(1), k.group(1)), m.group(1))


def read_nt(path: Path) -> list[tuple[str, str, str]]:
    triples = []
    for n, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        m = _NT.match(line)
        if not m:
            raise Refused(f"{path}:{n}: cannot parse this line; refusing to rewrite the file")
        triples.append((m.group(1), m.group(2), m.group(3)))
    return triples


def write_nt(path: Path, triples: list[tuple[str, str, str]]) -> None:
    lines = sorted({f"<{s}> <{p}> {o} ." for s, p, o in triples})
    path.write_text("\n".join(lines) + "\n")


# ---------- domain ----------

class Domain:
    def __init__(self, repo: Path, cfg: dict):
        self.repo, self.cfg = repo, cfg
        self.name = cfg["domain"]
        self.graph = cfg["graph"]
        self.prefix, self.ns = cfg["prefix"], cfg["ns"]
        self.data = repo / cfg["data"]
        self.db = repo / cfg["db"]
        self.shapes = repo / cfg["shapes"]
        self.kinds = cfg["kinds"]

    def kind(self, name: str) -> dict:
        if name not in self.kinds:
            raise Refused(f"unknown kind '{name}' in {self.name}. Kinds: {', '.join(self.kinds)}")
        return self.kinds[name]

    def pred(self, field: str) -> str:
        return RDFS_LABEL if field == "label" else self.ns + self.cfg.get("field_map", {}).get(field, field)

    def iri(self, ident: str) -> str:
        if re.search(r'[\s<>"{}|^`\\]', ident):
            raise Refused("invalid IRI identifier")
        return ident if ident.startswith("urn:") or "://" in ident else self.ns + ident

    def short(self, iri: str) -> str:
        short = iri[len(self.ns):] if iri.startswith(self.ns) else iri
        return {v: k for k, v in self.cfg.get("field_map", {}).items()}.get(short, short)

    def kind_of(self, triples, subject: str) -> str | None:
        for s, p, o in triples:
            if s == subject and p == RDF_TYPE:
                for name, k in self.kinds.items():
                    if o == f"<{self.ns}{k['class']}>":
                        return name
        return None

    def term(self, kind: dict, field: str, value: str) -> str:
        ftype = kind["fields"].get(field)
        if ftype is None:
            known = ", ".join(sorted(kind["fields"]))
            raise Refused(f"unknown field '{field}'. Known fields: {known}. "
                          f"Add it to {self.repo}/host-local interface config if it is really new.")
        if ftype == "date":
            try:
                dt.date.fromisoformat(value)
            except ValueError:
                raise Refused(f"{field} must be a date YYYY-MM-DD, got '{value}'")
            return lit(value, XSD + "date")
        if ftype == "decimal":
            if not re.fullmatch(r"-?\d+(\.\d+)?", value):
                raise Refused(f"{field} must be a number, got '{value}'")
            return lit(value, XSD + "decimal")
        if ftype == "bool":
            if value not in ("true", "false"):
                raise Refused(f"{field} must be true or false")
            return lit(value, XSD + "boolean")
        if ftype == "ref":
            return f"<{self.iri(value)}>"
        return lit(value)


# ---------- store ----------

def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    # Local database operations must not inherit ambient server routing or credentials.
    kw['env'] = {key: value for key, value in os.environ.items()
                 if not key.startswith(('QUIPU_', 'CAMAYOC_'))}
    return subprocess.run(cmd, text=True, capture_output=True, timeout=30, **kw)


def validate(dom: Domain, triples) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        data = Path(tmp) / "data.nt"
        write_nt(data, triples)
        r = run([QP, "validate", "--shapes", str(dom.shapes), "--data", str(data)])
    out = (r.stdout + r.stderr).strip()
    # qp validate exits 0 on violations, so read the verdict line, and treat
    # anything that is not an explicit "valid" as a refusal.
    if r.returncode != 0 or not out.startswith("valid"):
        raise Refused("shape validation failed, nothing written:\n" + out)


def rebuild(dom: Domain, triples=None) -> int:
    """Build a fresh local store from the triples (default: the tracked file), read it
    back, and only then write the file and swap the store in. Returns the triple count."""
    if triples is None:
        triples = read_nt(dom.data)
    count = len({(s, p, o) for s, p, o in triples})
    dom.db.parent.mkdir(parents=True, exist_ok=True)
    fresh = dom.db.with_name(dom.db.name + ".new")
    staged = dom.db.with_name(dom.db.name + ".staged.nt")

    def clean():
        for stale in (fresh, Path(str(fresh) + "-wal"), Path(str(fresh) + "-shm"), staged):
            stale.unlink(missing_ok=True)
    clean()
    write_nt(staged, triples)
    # knot, not ingest: ingest adds its own marker triples to the graph.
    r = run([QP, "knot", str(staged), "--graph", dom.graph, "--db", str(fresh)])
    if r.returncode != 0:
        clean()
        raise Refused("store rebuild failed, nothing written:\n" + r.stdout + r.stderr)
    loaded = run([QP, "shapes", "load", f"interface-{dom.name}", str(dom.shapes), "--db", str(fresh)])
    if loaded.returncode != 0:
        clean()
        raise Refused("shape loading failed, nothing written")
    got = store_count(dom, fresh)
    if got != count:
        clean()
        raise Refused(f"store rebuild read back {got} triples, expected {count}; nothing written")
    write_nt(dom.data, triples)
    staged.unlink(missing_ok=True)
    for ext in ("-wal", "-shm"):
        Path(str(dom.db) + ext).unlink(missing_ok=True)
    fresh.replace(dom.db)
    for ext in ("-wal", "-shm"):
        side = Path(str(fresh) + ext)
        if side.exists():
            side.replace(Path(str(dom.db) + ext))
    return count


def sparql(dom: Domain, query: str, db: Path | None = None) -> list[list[str]]:
    r = run([QP, "read", query, "--db", str(db or dom.db)])
    if r.returncode != 0:
        raise Refused("query failed:\n" + r.stdout + r.stderr)
    lines = r.stdout.splitlines()
    rows, started = [], False
    for line in lines:
        if set(line) == {"-"}:
            started = True
            continue
        if started:
            if not line.strip():
                break
            rows.append(line.split("\t"))
    return rows


def store_count(dom: Domain, db: Path | None = None) -> int:
    rows = sparql(dom, f"SELECT (COUNT(*) AS ?n) WHERE {{ GRAPH <{dom.graph}> {{ ?s ?p ?o }} }}", db)
    return int(rows[0][0]) if rows else 0


def commit_write(dom: Domain, triples, what: str) -> None:
    validate(dom, triples)
    n = rebuild(dom, triples)
    print(f"ok: {what}  [{dom.name}: {n} triples, graph {dom.graph}, local only]")


# ---------- commands ----------

def slug(text: str) -> str:
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", text.lower())).strip("-")[:60]


def parse_fields(pairs: list[str]) -> list[tuple[str, str]]:
    out, i = [], 0
    while i < len(pairs):
        key = pairs[i]
        if not key.startswith("--") or i + 1 >= len(pairs):
            raise Refused(f"expected --field value pairs, got '{key}'")
        out.append((key[2:], pairs[i + 1]))
        i += 2
    return out


def cmd_add(dom: Domain, args) -> None:
    kind = dom.kind(args.kind)
    fields = parse_fields(args.fields)
    given = dict(fields)
    ident = given.pop("id", None)
    fields = [(k, v) for k, v in fields if k != "id"]
    today = dt.date.today().isoformat()
    for field, default in kind.get("defaults", {}).items():
        if field not in given:
            fields.append((field, today if default == "today" else default))
            given[field] = fields[-1][1]
    missing = [f for f in kind["required"] if f not in given]
    if missing:
        raise Refused(f"{args.kind} needs: {', '.join('--' + m for m in missing)}")
    ident = ident or slug(given.get("label", ""))
    if not ident:
        raise Refused("give --id or --label")
    if not ident.startswith(kind["id_prefix"]):
        ident = kind["id_prefix"] + ident
    subject = dom.iri(ident)
    triples = read_nt(dom.data)
    if any(s == subject for s, _, _ in triples):
        raise Refused(f"{ident} already exists. Use: cy {dom.name} set {ident} <field> <value>")
    new = [(subject, RDF_TYPE, f"<{dom.ns}{kind['class']}>")]
    new += [(subject, dom.pred(f), dom.term(kind, f, v)) for f, v in fields]
    commit_write(dom, triples + new, f"added {args.kind} {ident}")


def cmd_add_many(dom: Domain, args) -> None:
    """One JSON object per line, each a {field: value} map (optional "id"). One write for all."""
    kind = dom.kind(args.kind)
    triples = read_nt(dom.data)
    have = {s for s, _, _ in triples}
    today = dt.date.today().isoformat()
    new, n = [], 0
    for ln, line in enumerate(Path(args.file).read_text().splitlines(), 1):
        if not line.strip():
            continue
        given = {k: str(v) for k, v in json.loads(line).items()}
        ident = given.pop("id", None) or slug(given.get("label", ""))
        for field, default in kind.get("defaults", {}).items():
            given.setdefault(field, today if default == "today" else default)
        missing = [f for f in kind["required"] if f not in given]
        if missing or not ident:
            raise Refused(f"{args.file}:{ln}: needs {', '.join(missing) or 'id or label'}; nothing written")
        if not ident.startswith(kind["id_prefix"]):
            ident = kind["id_prefix"] + ident
        subject = dom.iri(ident)
        if subject in have:
            if args.skip_existing:
                continue
            raise Refused(f"{args.file}:{ln}: {ident} already exists; nothing written (--skip-existing to pass over)")
        have.add(subject)
        new.append((subject, RDF_TYPE, f"<{dom.ns}{kind['class']}>"))
        new += [(subject, dom.pred(f), dom.term(kind, f, v)) for f, v in given.items()]
        n += 1
    commit_write(dom, triples + new, f"added {n} {args.kind}")


def cmd_set(dom: Domain, args) -> None:
    subject = dom.iri(args.id)
    triples = read_nt(dom.data)
    kname = dom.kind_of(triples, subject)
    if kname is None:
        raise Refused(f"{args.id} not found in {dom.name}. Use 'add' to create it.")
    kind = dom.kinds[kname]
    pred = dom.pred(args.field)
    term = dom.term(kind, args.field, args.value)
    if args.append:
        kept = triples
    else:
        kept = [t for t in triples if not (t[0] == subject and t[1] == pred)]
    commit_write(dom, kept + [(subject, pred, term)], f"{args.id} {args.field} = {args.value}")


def cmd_rm(dom: Domain, args) -> None:
    subject = dom.iri(args.id)
    triples = read_nt(dom.data)
    kept = [t for t in triples if t[0] != subject]
    if len(kept) == len(triples):
        raise Refused(f"{args.id} not found")
    commit_write(dom, kept, f"removed {args.id} ({len(triples) - len(kept)} triples; git keeps the history)")


def entities(dom: Domain, kname: str | None = None) -> dict[str, dict[str, list[str]]]:
    triples = read_nt(dom.data)
    wanted = None
    if kname:
        wanted = f"<{dom.ns}{dom.kind(kname)['class']}>"
    keep = {s for s, p, o in triples if p == RDF_TYPE and (wanted is None or o == wanted)}
    out: dict[str, dict[str, list[str]]] = {}
    for s, p, o in triples:
        if s in keep and p != RDF_TYPE:
            field = "label" if p == RDFS_LABEL else dom.short(p)
            out.setdefault(dom.short(s), {}).setdefault(field, []).append(
                dom.short(unlit(o)) if o.startswith("<") else unlit(o))
    return out


def cmd_list(dom: Domain, args) -> None:
    rows = entities(dom, args.kind)
    for cond in args.where or []:
        m = re.match(r"^(\w+)(~|=|!~)(.*)$", cond)
        if not m:
            raise Refused("--where takes field=value, field~substring or field!~substring")
        f, op, v = m.groups()

        def ok(ent):
            vals = [x.lower() for x in ent.get(f, [])]
            if op == "=":
                return v.lower() in vals
            hit = any(v.lower() in x for x in vals)
            return hit if op == "~" else not hit
        rows = {k: e for k, e in rows.items() if ok(e)}
    fields = args.fields.split(",") if args.fields else dom.kind(args.kind).get("summary", ["label"])
    if args.json:
        print(json.dumps(rows, indent=1, sort_keys=True))
        return
    for ident in sorted(rows):
        parts = [" / ".join(rows[ident].get(f, ["-"])) for f in fields]
        print(f"{ident}\t" + "\t".join(parts))
    print(f"({len(rows)} {args.kind})", file=sys.stderr)


def cmd_show(dom: Domain, args) -> None:
    ent = entities(dom).get(dom.short(dom.iri(args.id)))
    if ent is None:
        raise Refused(f"{args.id} not found")
    print(args.id)
    for f in sorted(ent):
        for v in ent[f]:
            print(f"  {f}: {v}")


def cmd_view(dom: Domain, args) -> None:
    """Named views from the domain config, e.g. 'job rules comp' or 'job pipeline'."""
    view = dom.cfg.get("views", {}).get(args.view)
    ns = argparse.Namespace(kind=view["kind"], where=list(view.get("where", [])),
                            fields=",".join(view["fields"]) if view.get("fields") else None, json=args.json)
    if args.arg and view.get("arg"):
        ns.where.append(f"{view['arg']}={args.arg}")
    cmd_list(dom, ns)


def cmd_q(dom: Domain, args) -> None:
    q = args.sparql
    if re.search(r"\bSERVICE\b", q, re.I):
        raise Refused("federated SERVICE queries are forbidden for local graphs")
    if "GRAPH" not in q.upper():
        q = re.sub(r"WHERE\s*\{(.*)\}", lambda m: f"WHERE {{ GRAPH <{dom.graph}> {{{m.group(1)}}} }}", q, count=1, flags=re.S | re.I)
    q = f"PREFIX {dom.prefix}: <{dom.ns}> PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#> " + q
    r = run([QP, "read", q, "--db", str(dom.db)])
    if r.returncode:
        raise Refused("query failed: " + r.stderr)
    sys.stdout.write(r.stdout)


def cmd_doctor(dom: Domain, args) -> None:
    triples = read_nt(dom.data)
    problems = []
    try:
        validate(dom, triples)
    except Refused as e:
        problems.append(str(e))
    in_store = store_count(dom) if dom.db.exists() else -1
    if in_store != len(triples):
        problems.append(f"store has {in_store} triples, file has {len(triples)} (run: cy {dom.name} rebuild)")
    r = run(["git", "-C", str(dom.repo), "status", "--porcelain", "--", str(dom.data)])
    if r.stdout.strip():
        problems.append(f"{dom.data.name} has uncommitted changes (run: cy {dom.name} publish)")
    counts = {k: len(entities(dom, k)) for k in dom.kinds}
    print(f"{dom.name}: {len(triples)} triples; " + ", ".join(f"{n} {k}" for k, n in counts.items()))
    for p in problems:
        print("PROBLEM: " + p)
    if problems:
        sys.exit(1)
    print("ok: file, store and shapes agree; nothing uncommitted")


def cmd_rebuild(dom: Domain, args) -> None:
    validate(dom, read_nt(dom.data))
    print(f"ok: rebuilt {dom.db} with {rebuild(dom)} triples")

