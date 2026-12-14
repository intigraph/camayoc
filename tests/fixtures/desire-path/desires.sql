-- Desire Path store fixture for scripts/dp-desires-to-quipu.py (dp schema v5 columns).
CREATE TABLE desires (
    id TEXT PRIMARY KEY, tool_name TEXT NOT NULL, tool_input TEXT,
    error TEXT NOT NULL, category TEXT, source TEXT, session_id TEXT,
    cwd TEXT, timestamp TEXT NOT NULL, metadata TEXT
);
INSERT INTO desires VALUES
 ('d1', 'Bash', '{"command":"cargo-nextest run"}', 'bash: cargo-nextest: command not found', 'env-need', 'claude-code', 's1', '/w', '2026-12-01T10:00:00.123456789Z', NULL),
 ('d2', 'Bash', '{"command":"API_TOKEN=hunter2 cargo-nextest run"}', 'bash: cargo-nextest: command not found', 'env-need', 'claude-code', 's2', '/w', '2026-12-02T10:00:00Z', NULL),
 ('d3', 'Bash', '{"command":"st work item comments x"}', 'invalid choice: comments', 'missing-command', 'claude-code', 's1', '/w', '2026-12-03T10:00:00Z', '{"missing_command":"st work item comments"}'),
 ('d4', 'Bash', '{"command":"st work item comments y"}', 'invalid choice: comments', NULL, 'claude-code', 's3', '/w', '2026-12-04T10:00:00Z', '{"missing_command":"st work item comments"}'),
 ('d5', 'Bash', '{"command":"gh api repos/x --token hunter2"}', 'refused: direct gh api is not available to jobs
second line with output hunter2', 'rejected-call', 'claude-code', 's1', '/w', '2026-12-05T10:00:00Z', '{"command_shape":"gh:api"}'),
 ('d6', 'Bash', '{"command":"gh api repos/y"}', 'whatever', NULL, 'claude-code', 's2', '/w', '2026-12-06T10:00:00Z', '{"command_shape":"gh:api","rejection_reason":"refused: direct gh api is not available to jobs"}'),
 ('d7', 'mcp__quipu__quipu_knot', '{"turtle":"secret"}', 'write requires bearer', NULL, 'claude-code', 's4', '/w', '2026-12-07T10:00:00Z', '{"requested_scope":"quipu:write graph=urn:aegis:feedback"}'),
 ('d8', 'Read', NULL, 'Repeated pattern: Read -> Grep -> Read', 'turn-pattern', 'transcript-analysis', NULL, NULL, '2026-12-08T10:00:00Z', '{"pattern":"Read -> Grep -> Read","sessions":3}'),
 ('d9', 'Bash', '{"command":"st inbox -d lead hunter2"}', 'exit 1', 'argument-desire', 'claude-code', 's5', '/w', '2026-12-09T10:00:00Z', '{"argument_desires":[{"rule":"st-inbox-stdin","shape":"st inbox -d <agent> -"}],"command_shape":"cd/st:inbox/tail"}'),
 ('d10', 'Bash', '{"command":"ls"}', 'Exit code 1 hunter2', NULL, 'claude-code', 's1', '/w', '2026-12-10T10:00:00Z', NULL),
 ('d11', 'Bash', '{"command":"ls"}', 'Exit code 1', 'future-category', 'claude-code', 's1', '/w', '2026-12-11T10:00:00Z', NULL);
