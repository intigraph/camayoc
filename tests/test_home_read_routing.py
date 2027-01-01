"""Home reads must bypass writer configuration even for a routed graph."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from camayoc_cli import routing


HOME = 'https://home.example'
WRITER = 'https://writer.example'
GRAPH = 'urn:example:routed'
READ_PATHS = (
    '/query', '/ask', '/resolve', '/health', '/search', '/search/nodes',
    '/search_nodes', '/stats', '/entity_history',
)


class HomeReadRoutingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = Path(tmp.name) / 'routes.json'
        self.credential = str(Path(tmp.name) / 'writer.token')
        self.config.write_text(json.dumps({
            GRAPH: {'endpoint': WRITER, 'credential_file': self.credential},
        }))
        env = patch.dict(os.environ, {'CAMAYOC_GRAPH_ROUTES': str(self.config)})
        env.start()
        self.addCleanup(env.stop)

    def assert_home_reads(self):
        for path in READ_PATHS:
            with self.subTest(path=path), patch.object(routing, 'routes', wraps=routing.routes) as routes:
                self.assertEqual(routing.destination(HOME, path, {'graph': GRAPH}), (HOME, None))
                routes.assert_not_called()

    def test_routed_graph_only_selects_writer_for_knot(self):
        self.assert_home_reads()
        self.assertEqual(routing.destination(HOME, '/knot', {'graph': GRAPH}),
                         (WRITER, self.credential))

    def test_malformed_routes_refuse_knot_but_leave_reads_at_home(self):
        self.config.write_text('{')
        self.assert_home_reads()
        with self.assertRaisesRegex(routing.RoutingError, 'invalid graph routes configuration'):
            routing.destination(HOME, '/knot', {'graph': GRAPH})
