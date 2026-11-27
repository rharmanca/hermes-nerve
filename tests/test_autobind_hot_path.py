"""The pre-tool hook runs on every tool call and Hermes fails it closed on timeout.

Ordinary (non-Kanban-worker) sessions pass session/cron/subagent ids as the
hook ``task_id``. Those ids can never name a Kanban card, so the hook must not
look them up on the board or write a supervision diagnostic for them; doing so
put a SQLite write transaction (30 s busy timeout) on the hot path and grew the
supervision database by ~20k rows/day.
"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hermes_nerve.work import autobind, hooks, runtime
from hermes_nerve.work.autobind import ensure_kanban_binding, looks_like_kanban_task_id

KEYS = ("HERMES_KANBAN_TASK_ID", "HERMES_KANBAN_TASK", "HERMES_KANBAN_RUN_ID", "HERMES_NERVE_DOD_HASH")


def _diagnostic_count(sup, kind: str) -> int:
    with sup.store.read() as con:
        return con.execute(
            "SELECT count(*) FROM supervision_diagnostics WHERE kind=?", (kind,)
        ).fetchone()[0]


class AutobindHotPathTests(unittest.TestCase):
    def setUp(self):
        autobind._diagnostic_seen.clear()
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        clean = {k: v for k, v in os.environ.items() if k not in KEYS}
        env_patch = patch.dict(os.environ, clean, clear=True)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        runtime.configure(enabled=True, store_path=str(Path(self._td.name) / "work.db"), provider_decisions_enabled=False)
        self.sup = runtime.supervisor()
        self.addCleanup(runtime.set_supervisor_for_tests, None, enabled_value=False)

    def test_kanban_task_id_shape(self):
        for value in ("t_ab12cd34", "t_pinned", "t_dev7"):
            self.assertTrue(looks_like_kanban_task_id(value), value)
        for value in (
            "", "t", "20261126_101500_abcdef", "cron:4bb40273124b", "local-1234",
            "sd-9f2c", "a75476196cf9", "3f2b8c1e-1111-2222-3333-444455556666", "session-xyz",
        ):
            self.assertFalse(looks_like_kanban_task_id(value), value)

    def test_session_id_skips_board_lookup_and_diagnostic(self):
        with patch.object(autobind, "_load_canonical_task") as load:
            for _ in range(25):
                self.assertIsNone(ensure_kanban_binding(self.sup, task_id="20261126_101500_abcdef", session_id="s"))
        load.assert_not_called()
        self.assertEqual(_diagnostic_count(self.sup, "autobind_task_missing"), 0)

    def test_pre_tool_call_for_ordinary_session_never_reads_supervision_store(self):
        with patch.object(autobind, "_load_canonical_task") as load, \
                patch.object(type(self.sup.store), "current_identity") as current:
            for _ in range(10):
                self.assertIsNone(hooks.pre_tool_call("terminal", {"command": "ls"}, task_id="cron:4bb40273124b", session_id="s"))
        load.assert_not_called()
        current.assert_not_called()

    def test_missing_kanban_task_diagnostic_is_deduplicated(self):
        with patch.object(autobind, "_load_canonical_task", return_value=None) as load:
            for _ in range(25):
                self.assertIsNone(ensure_kanban_binding(self.sup, task_id="t_ab12cd34", session_id="s"))
        self.assertEqual(load.call_count, 25)
        self.assertEqual(_diagnostic_count(self.sup, "autobind_task_missing"), 1)

    def test_dispatcher_pinned_env_still_looks_up_board(self):
        os.environ["HERMES_KANBAN_TASK"] = "t_pinned"
        with patch.object(autobind, "_load_canonical_task", return_value=None) as load:
            ensure_kanban_binding(self.sup, task_id="20261126_101500_abcdef", session_id="s")
        load.assert_called_once()
        self.assertEqual(_diagnostic_count(self.sup, "autobind_task_missing"), 1)


if __name__ == "__main__":
    unittest.main()
