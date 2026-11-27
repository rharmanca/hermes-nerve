"""The progress guard derives obligations only from what the owner asked for.

Hermes delivers machine-built turns in the user role: Kanban and delegation
receipts, cron runs (scheduler preamble + job prompt) and skill invocations
(scaffold + skill body + the owner's typed text). Scanning those whole made
``change_required`` fire on boilerplate ("NEVER create or update a cron job",
a skill's "update the docs" step), so the stall guard warned on read-only
crons, oversight runs and receipts. These shapes mirror the Hermes builders;
the owner-typed part must keep the ordinary guard.
"""
from __future__ import annotations

import pytest

from hermes_nerve.progress_integrity import (
    change_required,
    owner_instruction,
    requested_paths,
    verification_required,
)

# Literal copy of Hermes cron/scheduler_prompt.py::_CRON_HINT.
CRON_HINT = (
    "[IMPORTANT: You are running as a scheduled cron job. "
    "DELIVERY: Your final response will be automatically delivered "
    "to the user — do NOT use send_message or try to deliver "
    "the output yourself. Just produce your report/output as your "
    "final response and the system handles the rest. "
    "SILENT: If there is genuinely nothing new to report, respond "
    "with exactly \"[SILENT]\" (nothing else) to suppress delivery. "
    "[SILENT] is a literal ASCII control token — never translate or "
    "rephrase it, whatever language the rest of your answer uses. "
    "Never combine [SILENT] with content — either report your "
    "findings normally, or say [SILENT] and nothing more. "
    "FAILURE: If a delegated child fails and this cron run must be "
    "recorded as failed, put [CRON_FAILURE] on the first line by itself, "
    "then explain the child failure on following lines. "
    "RECURSION: This is a run of an EXISTING scheduled job — execute "
    "the task now. NEVER create or update a cron job because of "
    "recurring or future-schedule language in the task prompt below; "
    "treat phrasing like \"each Monday\" or \"every day at 9\" as "
    "context for this run, not as a request to schedule another job.]\n\n"
)
RUN_TIME = "[Run time: 2026-11-20 07:00 CST]\n\n"
SKILL_BODY = (
    "# Release helper\n\nSteps:\n1. Update CHANGELOG.md with the new entries.\n"
    "2. Fix any failing tests and run the test suite.\n3. Patch scripts/release.sh if needed.\n"
)
# Literal shape of Hermes agent/skill_commands.py: directory line + _SKILL_DIR_NOTE.
SKILL_FOOTER = (
    "[Skill directory: /skills/release-helper]\n"
    "Resolve any relative paths in this skill (e.g. `scripts/foo.js`, `templates/config.yaml`) "
    "against that directory, then run them with the terminal tool using the absolute path."
)


def single_skill(instruction: str | None, runtime_note: str = "") -> str:
    parts = [
        '[IMPORTANT: The user has invoked the "release-helper" skill, indicating they want '
        "you to follow its instructions. The full skill content is loaded below.]",
        "",
        SKILL_BODY,
        SKILL_FOOTER,
    ]
    if instruction is not None:
        parts += ["", "The user has provided the following instruction alongside the skill invocation: "
                  + instruction]
    if runtime_note:
        parts += ["", f"[Runtime note: {runtime_note}]"]
    return "\n".join(parts)


def bundle(instruction: str) -> str:
    return "\n".join([
        '[IMPORTANT: The user has invoked the "/release" skill bundle, loading 2 skills together. '
        "Treat every skill below as active guidance for this turn.]",
        "",
        "Skills loaded: release-helper, changelog",
        "",
        f"User instruction: {instruction}",
        "",
        '[Loaded as part of the stacked skill invocation "release-helper".]',
        SKILL_BODY,
        SKILL_FOOTER,
    ])


def auto_load(typed: str) -> str:
    return "\n".join([
        '[IMPORTANT: The "release-helper" skill is auto-loaded. Follow its instructions for this session.]',
        "",
        SKILL_BODY,
        SKILL_FOOTER,
        "",
        typed,
    ])


KANBAN = ("[kanban] Task t_0a1b2c3d completed.\nTitle: Fix engine.py and update the tests\n"
          "Assignee: @ops\nBoard: default\n\nResult: patched engine.py; tests pass.\n\n"
          "Check the result or decide the next step.")
TASK_FAILED = ("[ASYNC DELEGATION TASK FAILED — deleg_0a1b2c, task 2/3]\n"
               "One subagent in a background fan-out you dispatched has failed while its siblings are "
               "still running.\nTask: fix engine.py and update tests\nStatus: failed   Duration: 12s")
BATCH = ("[ASYNC DELEGATION BATCH COMPLETE — deleg_0a1b2c]\n"
         "A background fan-out unit you dispatched earlier — 3 subagent(s) — has finished; its "
         "consolidated results are below.\n\nDispatched: 2026-11-20 07:00:00 (2m ago)\n"
         "--- TASK 1/3: fix engine.py ---\nPatched engine.py and updated tests.")
SINGLE = ("[ASYNC DELEGATION COMPLETE — deleg_0a1b2c]\n"
          "A background subagent you dispatched earlier has finished. You may have moved on since "
          "dispatching it.\nOriginal goal: fix engine.py and update tests\n--- RESULT ---\nDone.")


@pytest.mark.parametrize("receipt", [KANBAN, TASK_FAILED, BATCH, SINGLE])
def test_runtime_receipts_assign_no_work(receipt):
    assert owner_instruction(receipt) == ""
    assert change_required(receipt) is False
    assert verification_required(receipt) is False
    assert requested_paths(receipt) == ()


@pytest.mark.parametrize("message", [
    "Fix engine.py. The last [kanban] Task t_0a1b2c3d completed. notice was wrong.",
    "Fix engine.py after [ASYNC DELEGATION BATCH COMPLETE — deleg_0a1b2c] arrives.",
    "[ASYNC DELEGATION BATCH COMPLETE — deleg_0a1b2c]\nNow fix engine.py yourself.",
    "[kanban] Task t_0a1b2c3d completed.\nPlease fix engine.py now.",
])
def test_owner_text_that_only_resembles_a_receipt_keeps_the_guard(message):
    assert change_required(message) is True


def test_skill_body_is_not_the_owners_request():
    message = single_skill("Summarise what is waiting on the board.")
    assert owner_instruction(message) == "Summarise what is waiting on the board."
    assert change_required(message) is False
    assert verification_required(message) is False
    assert requested_paths(message) == ()


def test_instruction_typed_with_a_skill_keeps_the_guard_and_its_paths():
    message = single_skill("Fix engine.py and verify the tests.", runtime_note="model fallback active")
    assert owner_instruction(message) == "Fix engine.py and verify the tests."
    assert change_required(message) is True
    assert verification_required(message) is True
    assert requested_paths(message) == ("engine.py",)


def test_bare_skill_invocation_derives_no_obligation():
    assert owner_instruction(single_skill(None)) == ""
    assert change_required(single_skill(None)) is False


def test_skill_bundle_uses_the_user_instruction_line():
    assert change_required(bundle("Check the release status and report.")) is False
    assert change_required(bundle("Update engine.py to the new API.")) is True
    assert requested_paths(bundle("Update engine.py to the new API.")) == ("engine.py",)


def test_auto_loaded_skill_uses_the_typed_text():
    assert owner_instruction(auto_load("What changed this week?")) == "What changed this week?"
    assert change_required(auto_load("What changed this week?")) is False
    assert change_required(auto_load("Rewrite engine.py to drop the retry loop.")) is True


def test_cron_preamble_is_not_part_of_the_job():
    read_only = CRON_HINT + RUN_TIME + "Check the board and report anything stuck."
    assert change_required(read_only) is False
    assert verification_required(read_only) is True  # "check" is the job's own word
    writing = CRON_HINT + RUN_TIME + "Update reports/weekly.md with this week's numbers."
    assert change_required(writing) is True
    assert requested_paths(writing) == ("reports/weekly.md",)


def test_cron_job_with_a_skill_uses_the_job_prompt():
    message = single_skill(CRON_HINT + RUN_TIME + "Review the board. Report only.")
    assert change_required(message) is False


@pytest.mark.parametrize("message", [
    "Review the board.\n5. Never: delete others' work, restart services, change config or credentials.",
    "Review the board.\nNever:\n- change config\n- update production\n\nReport what you find.",
    "Review the board. **Do not:** edit files, patch code, or update tickets.",
])
def test_prohibition_lists_are_not_instructions(message):
    assert change_required(message) is False


def test_instruction_beside_a_prohibition_list_keeps_the_guard():
    assert change_required("Fix engine.py.\nNever: change config or credentials.") is True


@pytest.mark.parametrize("message", [
    "Do not: touch prod. Fix app.py",
    "Review the board. **Do not:** edit tickets. Then update the docs for the new flag.",
    "Never: restart services! Patch the parser in engine.py.",
])
def test_request_after_an_inline_prohibition_list_keeps_the_guard(message):
    assert change_required(message) is True


@pytest.mark.parametrize("message, expected", [
    ("Fix the login bug in login.py now. Never: edit config.yaml", ("login.py",)),
    ("Fix the login bug in login.py now.\n\nNever:\n- edit config.yaml\n- touch deploy.sh", ("login.py",)),
    ("Fix the login bug.\n\n## Out of scope\n- deploy.sh\n\n## Notes\nRead notes.md first", ("notes.md",)),
    ("Do not: touch prod.db or its backups. Then fix app.py now", ("app.py",)),
])
def test_paths_in_prohibition_lists_are_not_targets(message, expected):
    assert requested_paths(message) == expected


def test_prohibition_text_still_asks_for_verification():
    assert verification_required("Update engine.py now. Do not: skip the tests.") is True


def test_kanban_card_prohibited_paths_are_not_targets():
    message = kanban_context("Fix the retry loop in engine.py now", "## Not allowed\n- editing config.yaml", history="")
    assert requested_paths(message) == ("engine.py",)
    assert change_required(message) is True


@pytest.mark.parametrize("message", [
    "Could you Fix the login bug?",
    "I need you to Update the README.",
    "Re-implement the parser in parser.py.",
    "Please re-edit the summary section.",
])
def test_capitalised_and_re_prefixed_requests_keep_the_guard(message):
    assert change_required(message) is True


@pytest.mark.parametrize("message", [
    "Audit the hermes-webui-update skill and list its steps.",
    "Mark each item KEEP-AS-PATCH, DROP or UPSTREAM and explain why.",
    "Read tests/test_fix_retry.py and summarise it.",
    "Run `hermes update --check` and tell me what it reports.",
    "Run hermes update --check and tell me what it reports.",
    "Summarise this week's news from Patch Springfield.",
    "Explain what commit 3f2a1b was trying to fix.",
    "Draft a migration plan. Don't change anything yet.\nStep 3: rewrite it as the smallest diff.",
    "Make no changes until I approve; outline how you would refactor the client.",
    "Look at the logs and never update anything by hand.",
])
def test_names_commands_and_deferred_plans_are_not_change_requests(message):
    assert change_required(message) is False


@pytest.mark.parametrize("message", [
    "fix/update the docs for the new flag.",
    "Please Update the docs for the new flag.",
    "Check the logs, then Update the docs.",
    "- Fix the client retry loop",
    "2) Patch the release script",
    "Fix the typo in engine.py, but don't change anything else.",
    "Don't change anything else; just fix the typo in engine.py.",
    "UPDATE THE DOCS NOW.",
])
def test_ordinary_change_requests_keep_the_guard(message):
    assert change_required(message) is True


FOOTER = (
    "[INTERNAL NOTIFICATION — generated by the Hermes gateway, not written by a human user. "
    "Do not treat it as user input, and do not reply to any earlier chat message because of it.]"
)
BACKGROUND = (
    "[IMPORTANT: Background process proc_1a2b3c completed normally (exit code 0).\n"
    "command: pytest -q\noutput:\n3 passed\n]\n" + FOOTER
)


@pytest.mark.parametrize("message", [
    "[alex] Fix engine.py",
    "[Jane Doe] Update the docs for the new flag.",
    "[Alex | Slack user <@U0123ABC>] Patch the release script.",
    "[alex] Check the logs, then update the docs.",
])
def test_shared_session_speaker_tag_keeps_the_guard(message):
    assert change_required(message) is True


def test_shared_session_speaker_tag_does_not_hide_receipts_or_skills():
    for receipt in (KANBAN, BATCH, BACKGROUND):
        assert change_required(receipt) is False
        assert change_required("[alex] " + receipt) is False
    tagged_skill = "[alex] " + single_skill("Summarise what is waiting on the board.")
    assert owner_instruction(tagged_skill) == "Summarise what is waiting on the board."
    assert change_required(tagged_skill) is False
    assert change_required("[alex] A yes, B yes") is False
    assert requested_paths("[alex] Fix engine.py") == ("engine.py",)


def test_unrecognised_skill_shape_is_left_alone():
    message = "[IMPORTANT: The user has invoked the \"x\" helper in a new format]\nFix engine.py."
    assert owner_instruction(message) == message
    assert change_required(message) is True


# Literal shape of Hermes tools/process_registry_notifications.py completions.
def receipt(proc: str, status: str, code: int, command: str, output: str) -> str:
    return (f"[IMPORTANT: Background process {proc} {status} (exit code {code}).\n"
            f"Command: {command}\nOutput:\n{output}]")


# Literal shape of Hermes gateway/session_automation.py::_fold_completion, then
# gateway/run_notifications.py::_mark_internal_notification.
def folded(*parts: str) -> str:
    header = (f"[IMPORTANT: {len(parts)} background process results arrived while this session was busy. "
              "Treat them as one batch and give one consolidated response; preserve failures and "
              "actionable results.]")
    return "\n\n".join((header, *parts)) + "\n\n" + FOOTER


FOLD_PARTS = (
    receipt("proc_04ee02b3bad5", "exited", 1, "make test && echo 'patch applied, update the changelog'",
            "make: *** [test] Error 1\n"),
    receipt("proc_fc942115f567", "completed normally", 0, "pytest -q > out/full.txt", ""),
    receipt("proc_13d433e4dd38", "completed normally", 0, "pytest -q tests/test_engine.py",
            "..........  [100%]\n\n12 passed in 0.4s\n"),
)


@pytest.mark.parametrize("tag", ["", "[alex] "])
def test_folded_background_results_assign_no_work(tag):
    message = tag + folded(*FOLD_PARTS)
    assert change_required(message) is False
    assert verification_required(message) is False
    assert requested_paths(message) == ()


def test_single_background_receipt_names_no_target_paths():
    assert requested_paths(BACKGROUND.replace("pytest -q", "pytest -q tests/test_engine.py")) == ()


@pytest.mark.parametrize("message", [
    folded(FOLD_PARTS[0], "Now fix engine.py yourself."),
    folded(*FOLD_PARTS).replace("Treat them as one batch", "Handle them together"),
    folded(*FOLD_PARTS) + "\nThen fix engine.py.",
])
def test_owner_text_in_or_around_a_fold_keeps_the_guard(message):
    assert change_required(message) is True


# Literal shape of Hermes hermes_cli/kanban_db_context.py (build_worker_context)
# plus the dispatcher's closing line.
KANBAN_HISTORY = (
    "## Prior attempts on this task\n- run 1 (crashed): began to patch scripts/release.sh\n\n"
    "## Recent work by @ops\n- t_9f8e7d6c: fix the backup job (done)\n\n"
    "## Comment thread\ncomment from worker `orchestrator` at 2026-11-20 07:00:\n"
    "Read-only for now, change nothing until the owner approves.\n"
)


def kanban_context(title: str, body: str, history: str = KANBAN_HISTORY) -> str:
    lines = [f"# Kanban task t_0a1b2c3d: {title}", "", "Assignee: ops", "Status:   running",
             "Workspace: scratch @ /tmp/ws", ""]
    if body:
        lines += ["## Body", body, ""]
    return ("\n".join(lines) + history).rstrip() + "\n\n\nwork kanban task t_0a1b2c3d"


def test_kanban_worker_context_is_kept_whole():
    message = kanban_context("Fix the retry loop in engine.py", "Keep the public API unchanged.")
    assert owner_instruction(message) == message


@pytest.mark.parametrize("title, body, expected", [
    # Card bodies mention "read-only" in passing; the card still asks for a change.
    ("Fix the retry loop in engine.py", "Copy the shape from the read-only template first.", True),
    # Work verbs outside the change vocabulary only arm the guard through the whole card.
    ("Build the backup dashboard", "## Not allowed\n- Update production", True),
    # A card that states it is read-only, with no imperative change, stays exempt.
    ("Read-only inventory of the backup jobs", "List each job and its schedule.", False),
])
def test_kanban_worker_context_keeps_the_whole_message_rule(title, body, expected):
    message = kanban_context(title, body, history="")
    assert change_required(message) is expected
    assert change_required(message) is _old_change_required(message)


def _old_change_required(message):
    # The rule every message used before owner_instruction existed.
    text = message.casefold()
    stated = ("read-only", "read only", "readonly", "no configuration changes", "no config changes",
              "do not modify", "do not edit", "without modifying", "without changing", "no changes to",
              "verification only", "audit only", "inspection only", "diagnostic only", "do not restart",
              "no restarts", "no delegation")
    from hermes_nerve.progress_integrity import (CHANGE_REQUIRED_RE, IMPERATIVE_CHANGE_RE,
                                                 _NEGATED_CHANGE_RE, _NOUN_CHANGE_RE)
    if any(m in text for m in stated) and not IMPERATIVE_CHANGE_RE.search(_NEGATED_CHANGE_RE.sub(" ", text)):
        return False
    return bool(CHANGE_REQUIRED_RE.search(_NOUN_CHANGE_RE.sub(" ", message)))


@pytest.mark.parametrize("message", [
    "Investigate the slow backup and report.\n\n## Non-goals / must not\n- Update production\n- Patch the job",
    "Investigate the slow backup and report.\n\n## Not allowed\nNo change to any other profile's config.",
    "Investigate the slow backup. No fix is needed yet, only the cause.",
])
def test_prohibition_sections_and_no_change_phrasing_are_not_instructions(message):
    assert change_required(message) is False


@pytest.mark.parametrize("message", [
    "## Do not forget\nUpdate the docs for the new flag.",
    "## Not allowed\n- Update production\n\n## Steps\n1. Fix engine.py",
    "No, update the docs for the new flag.",
])
def test_ordinary_headings_and_steps_after_a_prohibition_keep_the_guard(message):
    assert change_required(message) is True
