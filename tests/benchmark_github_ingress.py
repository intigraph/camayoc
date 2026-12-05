"""Compare single and batched drain writes against isolated, shape-checked stores.

Run with QUIPU_MEMORY_SERVER_BIN set to the server under test:
    PYTHONPATH=tests python3 tests/benchmark_github_ingress.py
Embedding is disabled by the shared lab fixture; this is a local throughput
measurement, not a prediction of production embedding or network latency.
"""
import argparse
import json
import re
import time
from unittest import mock

from test_github_ingress import BatchTests, ROOT, gi
from test_memory_write_safe_profiles import lab
import planes


def measure(deliveries, batch_limit):
    shapes = (ROOT / "shapes/github.shapes.ttl").read_text()
    namespace = re.search(r"@prefix aegis:\s*<([^>]+)>", shapes).group(1)
    with lab(base_ns=namespace) as post:
        status, result = post("/shapes", {"action": "load", "name": "github-benchmark",
                                          "turtle": shapes})
        if status != 200:
            raise RuntimeError((status, result))
        spool = BatchTests().spool(deliveries)
        writes = 0

        def request(path, body, **kwargs):
            nonlocal writes
            if path == "/episode":
                writes += 1
            status, result = post(path, body)
            if status != 200:
                raise RuntimeError((status, result))
            return result

        writer = gi.Writer()
        started = time.perf_counter()
        with mock.patch.object(planes, "_post", request):
            written = 0
            while written < deliveries:
                counts = gi.drain_once(spool, actor="benchmark", writer=writer,
                                       now=1, batch_limit=batch_limit)
                if counts != {"written": min(batch_limit, deliveries - written)}:
                    raise AssertionError((counts, list(spool.conn.execute("SELECT reason FROM deliveries"))))
                written += counts["written"]
        elapsed = time.perf_counter() - started
        status, result = post("/query", {"query": "SELECT (COUNT(?s) AS ?n) WHERE { GRAPH <" +
                              gi.graph_iri() + "> { ?s a <" + namespace + "GitHubActivity> } }"})
        if status != 200 or int(result["rows"][0]["n"]) != deliveries:
            raise AssertionError((status, result))
        spool.conn.close()
        return {"deliveries": deliveries, "batch_limit": batch_limit, "writes": writes,
                "seconds": round(elapsed, 4), "writes_per_second": round(writes / elapsed, 3),
                "deliveries_per_hour": round(deliveries * 3600 / elapsed),
                "read_back_activities": deliveries}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deliveries", type=int, default=100)
    parser.add_argument("--batch-limit", type=int, default=50)
    args = parser.parse_args()
    for size in (1, args.batch_limit):
        print(json.dumps(measure(args.deliveries, size)), flush=True)
