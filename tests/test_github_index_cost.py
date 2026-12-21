"""Opt-in comparison of identical ingress episodes on fresh disposable stores."""
import os
import time
import unittest
from unittest.mock import patch

import test_github_pr_index as fixture

gi = fixture.gi
ingress = fixture.ingress


def episode(size, mix):
    bodies = []
    for i in range(size):
        if mix == "mixed" and i % 2:
            push = dict(ingress.delivery("push")["body"], after=f"{i+1:040x}")
            bodies.append(gi.episode_for("push", push, actor="tester")[0])
        else:
            n = 1 if mix == "repeat" else i + 1
            bodies.append(ingress.LatestActivityOrderTests.pr_event(
                "synchronize" if mix == "repeat" else "opened", f"PR_kwDOTvaTnM8AAAAOrder{n}", n, f"{i+1:040x}",
                False, "open", f"2026-01-01T00:00:{i:02d}Z"))
    return gi.merge_episodes(bodies)


@unittest.skipUnless(os.environ.get("CAMAYOC_INDEX_COST") == "1", "offline cost experiment")
class IndexCost(unittest.TestCase):
    def test_cost(self):
        for size in (1, 4, 50):
            for mix in ("all", "mixed", "repeat"):
                for enabled in (False, True):
                    with self.subTest(size=size, mix=mix, enabled=enabled):
                        self.measure(size, mix, enabled)

    def measure(self, size, mix, enabled):
        case = fixture.OpenIndex()
        try:
            case.setUp()
            case.add(f"<{case.repo}> a:githubPRIndexReady true .")
            case.send("/shapes", {"action": "load", "name": "github-test",
                                  "turtle": (fixture.ROOT / "shapes/github.shapes.ttl").read_text()})
            batch = episode(size, mix)
            self.assertEqual(len(list(fixture.index.events(batch))), (size+1)//2 if mix == "mixed" else size)
            start = time.perf_counter()
            result = case.send("/episode", fixture.index.marked(batch) if enabled else batch)
            self.assertIsNot(result.get("conforms"), False)
            accepted = time.perf_counter()
            with patch("planes._post", wraps=case.send) as post:
                if enabled:
                    case.writer.finish(batch)
            end = time.perf_counter()
            total = end - start
            print(f"{size} {mix} {int(enabled)} requests={1+post.call_count} "
                  f"episode_ms={(accepted-start)*1000:.2f} finish_ms={(end-accepted)*1000:.2f} "
                  f"total_ms={total*1000:.2f} ms/event={total*1000/size:.3f} events/s={size/total:.1f}",
                  flush=True)
            if enabled:
                rows = case.read()
                expected = [1] if mix == "repeat" else list(range(1, size+1, 2 if mix == "mixed" else 1))
                self.assertEqual([r["number"] for r in rows], expected)
                if mix == "repeat":
                    self.assertEqual(rows[0]["head"], f"{size:040x}")
        finally:
            case.doCleanups()


IndexCost = fixture._guard(IndexCost, fixture.SERVER, "QUIPU_GITHUB_SERVER_BIN", "quipu-server")
