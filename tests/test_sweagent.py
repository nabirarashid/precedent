"""Tests for the nebius/SWE-agent adapter.

Run: python -m pytest tests/ -q
"""

from precedent.canonicalize import build_signature
from precedent.sweagent import command_to_step, normalize_spacing, to_trace_record


def row(*commands: str, target=False, instance="owner__repo-1", model="m"):
    msgs = [{"role": "system", "text": None, "system_prompt": "SETTING: ..."},
            {"role": "user", "text": "ISSUE: the bug report"}]
    for c in commands:
        msgs.append({"role": "ai", "text": f"Thinking.\n```\n{c}\n```"})
        msgs.append({"role": "user", "text": "observation"})
    return {"instance_id": instance, "model_name": model, "target": target,
            "exit_status": "submitted", "trajectory": msgs}


def tokens(*commands: str) -> list[str]:
    return build_signature(to_trace_record(row(*commands))).canonical_steps


def test_aci_command_tokens():
    assert tokens("open reproduce.py 100", "goto 58", "edit 10:20\nnew code\nend_of_edit",
                  "scroll_down", "create foo.py", "search_dir \"needle\" src", "submit") == \
        ["open", "goto", "edit", "scroll_down", "create", "search_dir", "submit"]


def test_shell_fallthrough_uses_bash_canonicalization():
    assert tokens("python reproduce.py") == ["bash.python"]
    assert tokens("python -m pytest tests/") == ["bash.python -m pytest"]
    assert tokens("grep -r foo src | head -5") == ["bash.grep"]
    assert tokens("cd /repo && python setup.py install") == ["bash.python"]


def test_spacing_artifacts_normalize():
    assert normalize_spacing("find. -name '*.py'") == "find . -name '*.py'"
    assert normalize_spacing("cd..") == "cd .."
    assert normalize_spacing("ls.dvc") == "ls .dvc"
    assert normalize_spacing("open file.py") == "open file.py"  # untouched
    assert normalize_spacing("findx.") == "findx."              # unknown program
    assert tokens("find. -name '*.py'") == ["bash.find"]
    assert tokens("ls.dvc") == ["bash.ls"]
    assert tokens("cd..") == ["bash.cd"]  # cd-only command falls back to cd


def test_arguments_never_appear_in_tokens():
    toks = tokens("open /very/secret/path.py 42",
                  "edit 1:2\nSECRET_CONTENT = 1\nend_of_edit",
                  "search_file \"secret needle\" lexicon/providers/memset.py")
    assert toks == ["open", "edit", "search_file"]
    assert not any("secret" in t.lower() or "memset" in t for t in toks)


def test_aci_args_are_surface_values_with_declared_roles():
    step = command_to_step("open reproduce.py 100", 0)
    assert step.arg_values == {"path": "reproduce.py", "line": "100"}
    assert step.arg_types == ["path:path", "line:line"]
    step = command_to_step("edit 10:20\nprint('x')\nend_of_edit", 0)
    assert step.arg_values["range"] == "10:20"
    assert "print('x')" in step.arg_values["body"]
    assert step.arg_types == ["range:range", "body:content"]


def test_record_identity_and_outcome():
    rec = to_trace_record(row("submit", target=True), 7)
    assert rec.run_id == "owner__repo-1::m::7"
    assert rec.task_id == "owner__repo-1"
    assert rec.agent_label == "m"
    assert rec.outcome_label.value == "success"
    assert rec.task_text == "ISSUE: the bug report"
    sig = build_signature(rec)
    assert sig.tool_call_count == 1 and sig.step_count == 2  # + the observation
