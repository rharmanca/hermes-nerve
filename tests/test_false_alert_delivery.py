"""False-alert reduction: what counts as a tool failure, and when a late warning still applies.

Hermes's sequential executor runs ``transform_tool_result`` (where Nerve appends
its warning) *before* ``post_tool_call`` (where Nerve reviews the result), so a
warning about one action reaches the model on a later result. These tests pin
the rules that keep such warnings from being wrong or redundant.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hermes_nerve import nervous

HOOK_TIMEOUT = "pre_tool_call plugin callback timed out or is still running"


class ScriptedEngine:
    script: list = []
    calls: list = []

    def __init__(self):
        pass

    @classmethod
    def reset(cls, *items):
        cls.script = list(items)
        cls.calls = []

    def decide(self, **kwargs):
        self.__class__.calls.append(("decide", kwargs))
        raise AssertionError("admission is disabled in these tests")

    def assess(self, **kwargs):
        self.__class__.calls.append(("assess", kwargs))
        choice = str(self.__class__.script.pop(0))
        return {
            "answers": {
                "intervention": {"type": "noul", "probability": 0.95},
                "next_control": {"type": "choice", "choice": choice, "confidence": 0.95, "probabilities": {choice: 0.95}},
            },
            "request_id": "req-assess",
            "latency_ms": 12.0,
        }


def terminal_result(output="", exit_code=0, meaning=None):
    body = {"output": output, "exit_code": exit_code, "error": None}
    if meaning:
        body["exit_code_meaning"] = meaning
    return json.dumps(body)


class FalseAlertDeliveryTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        env = patch.dict(os.environ, {
            "HERMES_NERVE_NERVOUS_EVENTS": str(Path(self._td.name) / "nervous.jsonl"),
            "HERMES_NERVE_OUTCOMES": str(Path(self._td.name) / "outcomes.jsonl"),
        }, clear=False)
        env.start()
        self.addCleanup(env.stop)
        ScriptedEngine.reset()

    def make_system(self, *, message="Fix the parser bug in src/app.py", mode="nudge_only"):
        system = nervous.NervousSystem(engine_factory=ScriptedEngine)
        system.configure(enabled=True, admission_enabled=False, mode=mode, challenge_confidence=0.86, call_threshold=0.58)
        system.start_turn(user_message=message, session_id="s1", turn_id="t1")
        return system

    def observe(self, system, call_id, tool_name, args, *, status="ok", result="", error_message=""):
        return system.observe_tool_call(
            tool_name=tool_name, args=args, status=status, result=result, error_message=error_message,
            tool_call_id=call_id, session_id="s1", turn_id="t1",
        )

    def inject(self, system, call_id, tool_name, args, *, result="ok", status="ok", error_message=""):
        return system.inject_challenge(
            result, turn_id="t1", session_id="s1", tool_call_id=call_id, tool_name=tool_name,
            args=args, status=status, error_message=error_message,
        )

    def metric(self, system, name):
        return system.report()["metrics"].get(name, 0)

    # -- classification -------------------------------------------------

    def test_pre_tool_call_timeout_block_is_a_harness_event_not_a_tool_failure(self):
        system = self.make_system()
        out = self.observe(
            system, "c1", "terminal", {"command": "ls"}, status="blocked",
            result=json.dumps({"error": HOOK_TIMEOUT}), error_message=HOOK_TIMEOUT,
        )
        self.assertEqual(out["reason"], "harness-hook-timeout")
        state = system.status(turn_id="t1")
        self.assertEqual(state["failure_episodes"], 0)
        self.assertIsNone(state["active_control"])
        self.assertEqual(state["pending_challenges"], 0)
        self.assertEqual(state["tool_actions"], 0, "a refused call must not spend the progress budget")
        self.assertEqual(self.metric(system, "harness_hook_timeouts"), 1)
        self.assertEqual(ScriptedEngine.calls, [])

    def test_real_policy_block_still_replans_locally(self):
        system = self.make_system()
        self.observe(
            system, "c1", "execute_code", {"code": "print(1)"}, status="blocked",
            result="BLOCKED: execute_code is not allowed in an unattended session",
            error_message="BLOCKED: execute_code is not allowed in an unattended session",
        )
        state = system.status(turn_id="t1")
        self.assertEqual(state["active_control"]["source"], "local-deterministic-failure")
        self.assertEqual(state["pending_challenges"], 1)

    def test_exit_code_hermes_marks_not_an_error_is_not_a_failure(self):
        system = self.make_system()
        for call_id, command, meaning in (
            ("c1", "grep -n needle src/app.py", "No matches found (not an error)"),
            ("c2", "diff a.txt b.txt", "Files differ (expected, not an error)"),
            ("c3", "test -f build/out.bin", "Condition evaluated to false (expected, not an error)"),
        ):
            out = self.observe(
                system, call_id, "terminal", {"command": command}, status="error",
                result=terminal_result(exit_code=1, meaning=meaning), error_message="exit 1",
            )
            self.assertNotIn("failure", out["router"]["reasons"], command)
        self.assertEqual(system.status(turn_id="t1")["failure_episodes"], 0)

    def test_exit_label_is_not_trusted_for_a_multi_segment_command(self):
        # Hermes labels the exit by the command's last segment; the failure can
        # sit in an earlier one.
        for command in (
            "pytest -q && grep -c passed out.txt",
            "make; test -f build/app",
            "python app.py | grep ERROR",
            "cd src\ngrep -n needle app.py",
        ):
            with self.subTest(command=command):
                system = self.make_system()
                self.observe(
                    system, "c1", "terminal", {"command": command}, status="error",
                    result=terminal_result(exit_code=1, meaning="No matches found (not an error)"),
                    error_message="exit 1",
                )
                self.assertEqual(system.status(turn_id="t1")["failure_episodes"], 1)

    def test_saved_original_status_belongs_to_its_own_session(self):
        system = self.make_system()
        # Another session's transformed result used the same tool-call id.
        system._remember_transformed_original("s2", "c1", "ok", "")
        blocked = "BLOCKED: execute_code is not allowed in an unattended session"
        self.observe(
            system, "c1", "execute_code", {"code": "print(1)"}, status="error",
            result=blocked + "\n\n<JEV_NERVOUS_SYSTEM>\n{}\n</JEV_NERVOUS_SYSTEM>", error_message=blocked,
        )
        self.assertEqual(system.status(turn_id="t1")["failure_episodes"], 1)

    def test_saved_original_applies_only_to_a_result_that_carries_the_block(self):
        system = self.make_system()
        system._remember_transformed_original("s1", "c1", "ok", "")
        blocked = "BLOCKED: execute_code is not allowed in an unattended session"
        self.observe(
            system, "c1", "execute_code", {"code": "print(1)"}, status="error",
            result=blocked, error_message=blocked,
        )
        self.assertEqual(system.status(turn_id="t1")["failure_episodes"], 1)

    def test_real_nonzero_exit_is_still_a_failure(self):
        system = self.make_system()
        self.observe(
            system, "c1", "terminal", {"command": "grep -P '(' src/app.py"}, status="error",
            result=terminal_result(output="grep: unmatched (", exit_code=2), error_message="exit 2",
        )
        self.assertEqual(system.status(turn_id="t1")["failure_episodes"], 1)

    def test_failure_words_in_successful_output_are_not_contradictory_evidence(self):
        system = self.make_system()
        out = self.observe(
            system, "c1", "read_file", {"path": "logs/app.log"}, status="ok",
            result="12|ERROR connection failed\n13|user not found\n14|permission denied",
        )
        self.assertNotIn("contradictory-evidence", out["router"]["reasons"])
        self.assertNotIn("failure", out["router"]["reasons"])
        self.assertEqual(system.status(turn_id="t1")["failure_episodes"], 0)

    def test_result_carrying_nerves_own_warning_is_judged_by_its_original_status(self):
        system = self.make_system()
        for i in range(1, 13):
            self.observe(system, f"c{i}", "read_file", {"path": f"docs/n{i}.md"}, result="notes")
        self.assertEqual(system.status(turn_id="t1")["pending_challenges"], 1)
        clean = terminal_result(output="3 files", exit_code=0)
        transformed = self.inject(system, "c13", "terminal", {"command": "ls src"}, result=clean)
        self.assertIn("<JEV_NERVOUS_SYSTEM>", transformed)
        # Hermes re-derives the observer status from the *transformed* string; the
        # appended block breaks JSON parsing and its '"error": null' reads as a failure.
        self.observe(
            system, "c13", "terminal", {"command": "ls src"}, status="error",
            result=transformed, error_message="error",
        )
        self.assertEqual(system.status(turn_id="t1")["failure_episodes"], 0)

    def test_strip_nerve_blocks_removes_only_the_appended_block(self):
        block = '\n\n<JEV_NERVOUS_SYSTEM>\n{"type": "JEV_DECISION_CHALLENGE"}\n</JEV_NERVOUS_SYSTEM>'
        self.assertEqual(nervous.strip_nerve_blocks("payload" + block), "payload")
        self.assertEqual(nervous.strip_nerve_blocks("payload"), "payload")

    # -- delivery of late warnings --------------------------------------

    def _deterministic_failure(self, system):
        self.observe(
            system, "c1", "execute_code", {"code": "print(1)"}, status="error",
            result="BLOCKED: execute_code is not allowed in an unattended session",
        )
        self.assertEqual(system.status(turn_id="t1")["pending_challenges"], 1)

    def test_late_replan_is_dropped_once_the_assistant_moved_on(self):
        system = self.make_system()
        self._deterministic_failure(system)
        self.assertIsNone(self.inject(system, "c2", "read_file", {"path": "README.md"}, result="text"))
        self.assertEqual(system.status(turn_id="t1")["pending_challenges"], 0)
        self.assertEqual(self.metric(system, "challenges_stale_moved_on"), 1)

    def test_late_replan_is_delivered_when_the_failed_action_is_repeated_and_fails_again(self):
        system = self.make_system()
        self._deterministic_failure(system)
        transformed = self.inject(
            system, "c2", "execute_code", {"code": "print(1)"},
            result="BLOCKED: execute_code is not allowed in an unattended session", status="error",
            error_message="BLOCKED: execute_code is not allowed in an unattended session",
        )
        self.assertIn("Do not repeat the same tool with the same arguments", transformed)

    def test_late_replan_is_dropped_when_the_repeat_succeeded(self):
        system = self.make_system()
        self._deterministic_failure(system)
        self.assertIsNone(self.inject(system, "c2", "execute_code", {"code": "print(1)"}, result="1"))
        self.assertEqual(self.metric(system, "challenges_stale_repeat_succeeded"), 1)

    def test_warning_on_its_own_result_is_delivered(self):
        system = self.make_system()
        self._deterministic_failure(system)
        transformed = self.inject(
            system, "c1", "execute_code", {"code": "print(1)"}, status="error",
            result="BLOCKED: execute_code is not allowed in an unattended session",
        )
        self.assertIn("JEV_DECISION_CHALLENGE", transformed)

    def _remote_challenge(self, choice):
        ScriptedEngine.reset(choice)
        system = self.make_system()
        out = self.observe(
            system, "c1", "terminal", {"command": "python tools/sync.py"}, status="error",
            result="Traceback: connection failed after 501 ms", error_message="connection failed after 501 ms",
        )
        self.assertTrue(out["forwarded"])
        self.assertTrue(system.drain())
        self.assertEqual(system.status(turn_id="t1")["pending_challenges"], 1)
        return system

    def test_late_remote_retry_advice_is_dropped(self):
        system = self._remote_challenge("RETRY")
        self.assertIsNone(self.inject(system, "c2", "read_file", {"path": "tools/sync.py"}, result="code"))
        self.assertEqual(self.metric(system, "challenges_stale_late_retry"), 1)

    def test_late_remote_escalation_is_always_delivered(self):
        system = self._remote_challenge("ESCALATE")
        transformed = self.inject(system, "c2", "read_file", {"path": "tools/sync.py"}, result="code")
        self.assertIn("ESCALATE", transformed)

    def test_stall_warning_is_dropped_once_a_relevant_change_is_made(self):
        system = self.make_system()
        for i in range(1, 13):
            self.observe(system, f"c{i}", "read_file", {"path": f"docs/n{i}.md"}, result="notes")
        self.assertEqual(system.status(turn_id="t1")["pending_challenges"], 1)
        args = {"path": "src/app.py", "old_string": "a", "new_string": "b"}
        self.assertIsNone(self.inject(system, "c13", "patch", args, result='{"success": true}'))
        self.assertEqual(self.metric(system, "challenges_stale_progress_made"), 1)

    def test_stall_warning_is_delivered_while_inspection_continues(self):
        system = self.make_system()
        for i in range(1, 13):
            self.observe(system, f"c{i}", "read_file", {"path": f"docs/n{i}.md"}, result="notes")
        transformed = self.inject(system, "c13", "read_file", {"path": "docs/n13.md"}, result="notes")
        self.assertIn("without task-relative progress", transformed)


class ClassifierBoundaryTests(unittest.TestCase):
    def test_harness_hook_timeout(self):
        self.assertTrue(nervous.harness_hook_timeout("blocked", json.dumps({"error": HOOK_TIMEOUT}), HOOK_TIMEOUT))
        self.assertTrue(nervous.harness_hook_timeout("error", json.dumps({"error": HOOK_TIMEOUT}), ""))
        self.assertFalse(nervous.harness_hook_timeout("ok", "log line: " + HOOK_TIMEOUT, ""))
        self.assertFalse(nervous.harness_hook_timeout("blocked", "BLOCKED: approval required", ""))
        # Only Hermes's exact refusal counts, not output that quotes or wraps it.
        self.assertFalse(nervous.harness_hook_timeout("error", "grep hit: " + HOOK_TIMEOUT, "exit 1"))
        self.assertFalse(nervous.harness_hook_timeout("error", json.dumps({"error": "sync failed: " + HOOK_TIMEOUT}), ""))
        self.assertFalse(nervous.harness_hook_timeout(
            "error", "", "post_tool_call plugin callback timed out or is still running"
        ))

    def test_informational_exit(self):
        grep = "grep -n needle src/app.py"
        grep_no_match = terminal_result(exit_code=1, meaning="No matches found (not an error)")
        self.assertTrue(nervous.informational_exit("terminal", grep_no_match, grep))
        self.assertFalse(nervous.informational_exit("terminal", grep_no_match), "unknown command")
        self.assertFalse(nervous.informational_exit("terminal", grep_no_match, "pytest -q && " + grep))
        self.assertFalse(nervous.informational_exit("execute_code", grep_no_match, grep))
        self.assertFalse(nervous.informational_exit("terminal", terminal_result(exit_code=2), grep))
        self.assertFalse(nervous.informational_exit(
            "terminal",
            terminal_result(exit_code=1, meaning="Some directories were inaccessible (partial results may still be valid)"),
            "find / -name app.py",
        ))
        self.assertFalse(nervous.informational_exit("terminal", "not json", grep))
        errored = json.dumps({"output": "", "exit_code": 1, "error": "boom", "exit_code_meaning": "No matches found (not an error)"})
        self.assertFalse(nervous.informational_exit("terminal", errored, grep))


if __name__ == "__main__":
    unittest.main()
