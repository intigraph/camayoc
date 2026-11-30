"""Offline tests for the pendant front: declared-name gate, parameter bounds, empty result,
version on every answer. The query engine is a real local HTTP stub, not a mock of ask()."""
import http.server
import json
import threading
from pathlib import Path

import server as front

QUERIES = '''@prefix dct: <http://purl.org/dc/terms/> .
@prefix quipu: <https://quipu.dev/ontology/> .

<urn:quipu:query:repository_ideas> a quipu:StoredQuery ;
  quipu:queryName "repository_ideas" ;
  quipu:queryForm "SELECT" ;
  dct:description "Repository-owned repository ideas" ;
  quipu:sparqlTemplate """SELECT * WHERE { ?s ?p ?o } LIMIT 3""" .

<urn:quipu:query:by_topic> a quipu:StoredQuery ;
  quipu:queryName "by_topic" ;
  dct:description "Things about a topic" ;
  quipu:sparqlTemplate """SELECT * WHERE { ?s ?p "{{topic}}" }""" .
'''
CALLS = []


class Stub(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        CALLS.append(body)
        if body.get("params", {}).get("topic") == "error-200":
            out, code = json.dumps({"error": "query timed out"}).encode(), 200
        elif body.get("params", {}).get("topic") == "refuse-400":
            out, code = b'{"error":"bad parameter"}', 400
        else:
            rows = [] if body["name"].endswith("by_topic") else [{"s": f"x{i}"} for i in range(250)]
            out, code = json.dumps({"columns": ["s"], "rows": rows, "truncated": False}).encode(), 200
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


def make(tmp_path: Path, port: int) -> front.Pendant:
    (tmp_path / "queries.ttl").write_text(QUERIES)
    (tmp_path / "manifest.json").write_text(json.dumps({"producer": {"name": "quipu", "version": "0.19.7"},
                                                         "graph_hash": "sha256:abc"}))
    return front.Pendant({"PENDANT_DIR": str(tmp_path), "PENDANT_RELEASE": "quipu-ai-v0.19.7",
                          "PENDANT_SHA256": "e204", "QUERY_NAMESPACE": "pack-x",
                          "QUIPU_URL": f"http://127.0.0.1:{port}"})


def serve():
    srv = http.server.HTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_list_questions_declares_names_params_and_version(tmp_path):
    p = make(tmp_path, 1)
    out = p.list_questions()
    assert [q["name"] for q in out["questions"]] == ["repository_ideas", "by_topic"]
    assert out["questions"][1]["parameters"] == ["topic"]
    assert out["pendant"]["release"] == "quipu-ai-v0.19.7"


def test_undeclared_name_is_refused_without_calling_the_engine(tmp_path):
    srv = serve()
    CALLS.clear()
    out = make(tmp_path, srv.server_address[1]).ask("drop_everything")
    assert out["refused"] is True and "not a stored query" in out["reason"]
    assert out["pendant"]["release"] == "quipu-ai-v0.19.7"
    assert CALLS == []
    srv.shutdown()


def test_rows_are_capped_and_namespaced(tmp_path):
    srv = serve()
    CALLS.clear()
    out = make(tmp_path, srv.server_address[1]).ask("repository_ideas")
    assert CALLS == [{"name": "pack-x/repository_ideas", "params": {}}]
    assert out["row_count"] == 250 and len(out["rows"]) == front.MAX_ROWS and out["truncated"] is True
    assert "result" not in out
    srv.shutdown()


def test_empty_result_is_stated(tmp_path):
    srv = serve()
    out = make(tmp_path, srv.server_address[1]).ask("by_topic", {"topic": "merge"})
    assert out["result"] == "empty result" and out["row_count"] == 0
    assert out["pendant"]["release"] == "quipu-ai-v0.19.7"
    srv.shutdown()


def test_unknown_or_oversized_params_are_refused(tmp_path):
    p = make(tmp_path, 1)
    assert p.ask("by_topic", {"other": "x"})["refused"] is True
    assert p.ask("by_topic", {"topic": "x" * 500})["refused"] is True
    assert p.ask("by_topic", {"topic": {"nested": 1}})["refused"] is True


def test_engine_down_is_an_error_not_an_empty_result(tmp_path):
    out = make(tmp_path, 9).ask("repository_ideas")
    assert "error" in out and "result" not in out


def test_parser_reads_the_real_v0197_queries():
    real = Path("/srv/fleet/connector/pendant-0.19.7/queries.ttl")
    if not real.exists():
        return
    names = sorted(front.load_questions(real.read_text()))
    assert names == ["repository_decisions", "repository_freshness", "repository_ideas",
                     "repository_interfaces", "repository_start_here"]


def test_a_200_body_without_rows_is_an_error_not_an_empty_result(tmp_path):
    srv = serve()
    out = make(tmp_path, srv.server_address[1]).ask("by_topic", {"topic": "error-200"})
    assert "error" in out and "result" not in out
    srv.shutdown()


def test_engine_4xx_is_refused_not_unavailable(tmp_path):
    srv = serve()
    out = make(tmp_path, srv.server_address[1]).ask("by_topic", {"topic": "refuse-400"})
    assert out["refused"] is True and "HTTP 400" in out["reason"] and "result" not in out
    srv.shutdown()


def test_rate_limit_is_per_client_ip_and_slides():
    import asyncio
    now = [0.0]

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})

    limiter = front.RateLimit(app, per_minute=3, clock=lambda: now[0])

    async def hit(ip):
        out = []
        async def send(msg):
            if msg["type"] == "http.response.start":
                out.append(msg["status"])
        await limiter({"type": "http", "headers": [(b"x-forwarded-for", b"198.51.100.7, " + ip.encode())],
                       "client": ("127.0.0.1", 1)}, None, send)
        return out[0]

    async def run():
        assert [await hit("1.1.1.1") for _ in range(4)] == [200, 200, 200, 429]
        assert await hit("2.2.2.2") == 200          # another caller is unaffected
        now[0] = 61.0
        assert await hit("1.1.1.1") == 200          # the window slides
    asyncio.run(run())


def test_rate_limit_ignores_spoofed_first_hops_and_stays_bounded():
    import asyncio

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})

    limiter = front.RateLimit(app, per_minute=60, clock=lambda: 0.0)

    async def hit(xff):
        out = []
        async def send(msg):
            if msg["type"] == "http.response.start":
                out.append(msg["status"])
        await limiter({"type": "http", "headers": [(b"x-forwarded-for", xff)],
                       "client": ("127.0.0.1", 1)}, None, send)
        return out[0]

    async def run():
        # 61 requests whose first hop rotates but whose last hop (our proxy's) is constant.
        codes = [await hit(f"198.51.100.{i % 250}, 203.0.113.9".encode()) for i in range(61)]
        assert codes[:60] == [200] * 60 and codes[60] == 429
        for i in range(10050):
            await hit(f"203.0.{i // 250}.{i % 250}".encode())
        assert len(limiter.hits) <= 10000
    asyncio.run(run())
