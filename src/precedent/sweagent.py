"""nebius/SWE-agent-trajectories ingest adapter.

Per docs/notes/nebius-audit.md: a row is (instance_id, model_name, target,
exit_status, trajectory), where each `ai` message carries a fenced code block
whose first line is one SWE-agent command. Two command classes:

- The classic ACI set (open, goto, create, edit, search_dir, search_file,
  find_file, scroll_up, scroll_down, submit, exit): the token is the verb;
  paths, line numbers, search strings and edit bodies are SURFACE arg_values
  (roles declared in canonicalize.TOOL_ARG_ROLES).
- Anything else is a shell command: the Step is a `bash` tool call, so the
  existing bash canonicalization (compound rules, pipe rule, `python -m`
  lifting) applies unchanged and yields bash.python, bash.grep, ...

The audit's spacing artifact (a dropped space before ".": `find.`, `cd..`,
`ls.dvc`) is normalized before tokenizing with a conservative rule: a known
shell program name immediately followed by "." gets the space back. Only the
command's first word is touched, and only for the fixed program list below.

exit_status has no TraceRecord field and records.py gains none: probes carry
it alongside (the audit's rule); model_name rides in agent_label (METADATA).
"""

from __future__ import annotations

import re
from typing import Optional

from .canonicalize import arg_roles
from .records import OutcomeLabel, Source, Step, StepKind, TraceRecord

FENCE = re.compile(r"```(?:\w*)\n(.*?)```", re.DOTALL)

# verb -> how the rest of the command line becomes arg_values
ACI_COMMANDS = {
    "open", "goto", "create", "edit", "search_dir", "search_file",
    "find_file", "scroll_up", "scroll_down", "submit", "exit",
}

# The spacing-artifact fix list: shell programs observed in the audit's
# vocabulary plus the common coreutils. Conservative on purpose.
_KNOWN_PROGRAMS = ("find", "cd", "ls", "cat", "rm", "grep", "git", "python",
                   "python3", "pip", "mkdir", "cp", "mv", "echo", "touch", "head", "tail")
_SPACING_FIX = re.compile(
    rf"^({'|'.join(sorted(_KNOWN_PROGRAMS, key=len, reverse=True))})\."
)


def normalize_spacing(line: str) -> str:
    """`find. -name x` -> `find . -name x`; `cd..` -> `cd ..`; `ls.dvc` ->
    `ls .dvc`. Applies only to the first word, only for known program names."""
    return _SPACING_FIX.sub(r"\1 .", line, count=1)


def _aci_args(verb: str, rest: str, body: Optional[str]) -> dict:
    """SURFACE arg_values for an ACI command; never consulted for the token."""
    args: dict = {}
    if verb == "open":
        parts = rest.rsplit(None, 1)
        if len(parts) == 2 and parts[1].isdigit():
            args = {"path": parts[0], "line": parts[1]}
        elif rest:
            args = {"path": rest}
    elif verb == "goto":
        if rest:
            args = {"line": rest}
    elif verb == "create":
        if rest:
            args = {"path": rest}
    elif verb == "edit":
        if rest:
            args = {"range": rest}
        if body:
            args["body"] = body
    elif verb in ("search_dir", "search_file", "find_file"):
        if rest:
            args = {"query": rest}
    return args


def command_to_step(command_block: str, step_index: int) -> Step:
    """One fenced command block -> one TOOL_CALL Step."""
    lines = command_block.strip().splitlines() or [""]
    first = normalize_spacing(lines[0].strip())
    words = first.split()
    verb = words[0] if words else "unknown"
    if verb in ACI_COMMANDS:
        rest = first[len(verb):].strip()
        body = "\n".join(lines[1:]) if len(lines) > 1 else None
        tool, args = verb, _aci_args(verb, rest, body)
    else:  # shell command: route through the existing bash canonicalization
        tool, args = "bash", {"command": first}
    return Step(
        step_index=step_index,
        kind=StepKind.TOOL_CALL,
        tool_name=tool,
        arg_types=[f"{k}:{r}" for k, r in arg_roles(tool, args).items()],
        arg_values=args,
    )


def to_trace_record(row: dict, i: int = 0) -> TraceRecord:
    """One nebius row -> one TraceRecord (Source.SWE_AGENT). run_id is
    synthesized: the dataset has no trajectory id column."""
    steps: list[Step] = []
    task_text = None
    for msg in row.get("trajectory", []):
        role, text = msg.get("role"), msg.get("text") or ""
        if role == "user" and task_text is None:
            task_text = text  # the issue statement
            continue
        if role == "ai":
            blocks = FENCE.findall(text)
            if blocks:
                steps.append(command_to_step(blocks[0], len(steps)))
            continue
        if role == "user":
            steps.append(Step(step_index=len(steps), kind=StepKind.OBSERVATION, text=text))
    target = row.get("target")
    return TraceRecord(
        run_id=f"{row.get('instance_id')}::{row.get('model_name')}::{i}",
        source=Source.SWE_AGENT,
        source_ref=str(row.get("instance_id")),
        agent_label=str(row.get("model_name")) if row.get("model_name") else None,
        task_id=str(row.get("instance_id")) if row.get("instance_id") else None,
        task_text=task_text,
        steps=steps,
        outcome_label=(OutcomeLabel.SUCCESS if target is True
                       else OutcomeLabel.FAILURE if target is False
                       else OutcomeLabel.UNKNOWN),
        outcome_source="nebius_target" if target is not None else None,
    )
