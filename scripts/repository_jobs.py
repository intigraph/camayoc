"""Jobs source inputs carried by the native repository pendant surfaces."""

import hashlib
import json
from pathlib import Path

GRAPH = "urn:camayoc:jobs-source"
VENDORED_SHAPES = "vendor/recruitment-shapes.ttl"
# Camayoc-owned: names sh:NodeShape so a governed receiver admits the profiles.
PROFILE_SHAPES = "profile-shapes.ttl"
SHAPES = (VENDORED_SHAPES, PROFILE_SHAPES)
QUERIES = ("queries/by-kind.rq", "queries/run-conclusion.rq")
FILES = ("manifest.json", "jobs.ttl", *SHAPES, *QUERIES)


def inventory(source):
    pack = Path(source) / "packs/jobs"
    manifest = json.loads((pack / "manifest.json").read_text())
    if (manifest["name"] != "jobs" or manifest["data"] != ["jobs.ttl"]
            or manifest["shapes"] != list(SHAPES)
            or manifest["queries"] != list(QUERIES)):
        raise ValueError("unexpected jobs source inventory")
    hashes = {}
    for name in FILES:
        path = pack / name
        if path.is_symlink() or not path.is_file() or not path.stat().st_size:
            raise ValueError("missing or nonregular jobs source: " + name)
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    if hashes[VENDORED_SHAPES] != manifest["sources"]["quechua"]["sha256"]:
        raise ValueError("jobs recruitment shape pin mismatch")
    return {"name": "jobs", "version": manifest["version"], "source_sha256": hashes}


def queries(source):
    inventory(source)
    return [{"name": "camayoc_jobs_" + Path(name).stem.replace("-", "_"),
             "description": "Jobs pack: " + Path(name).stem
             + (" (provisional until run ingress exists)" if Path(name).stem == "run-conclusion" else ""),
             "template": (Path(source) / "packs/jobs" / name).read_text(),
             "params": []} for name in QUERIES]
