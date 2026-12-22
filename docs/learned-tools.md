# Learning tools from repeated work

Brainstorm · 2026-12-22 · Still open for discussion

The nightly dream can already turn repeated feedback into a lesson. It could
also learn a small Python function for the steps an agent keeps working out
from scratch. A function that Brain Dongle learns from Claude Code sessions
could help Codex or pi through [our MCP server](../hooks/MCP.md).

## An example

Take the [billing example](../README.md#one-lesson-three-tools). The lesson
says to edit the schema and regenerate the client. Three kinds of knowledge
could help the next agent act on that advice.

- **Preference.** Keep hand edits out of generated files.
- **Repo facts.** A particular schema produces a particular client. Running
  the generator overwrites local changes in that directory.
- **Procedure.** A function like `plan_regeneration(changed_paths, dirty_paths)`
  could name the affected clients, list their checks and flag any edits at
  risk. It could report an unknown schema instead of guessing.

The agent still decides how to change the schema. Python handles the parts
where the same inputs should give the same answer.

## How a tool might earn a place

1. Look for repeated steps in one repo's episodes. Keep the tool results,
   corrections and exceptions that explain when those steps worked.
2. Draft a function with explicit inputs, expected results and reasons to
   stop. Keep each version tied to its evidence.
3. Test it in isolation on fresh cases, including failures. Treat transcripts
   and generated code as untrusted. Never replay recorded commands on a live
   machine.
4. Make a reviewed version available within its scope. Track when it fails
   or needs a correction so we can revise it, retire it or restore a prior version.

MCP could [announce new tools](https://modelcontextprotocol.io/specification/2026-07-28/server/tools)
as the library changes. Or a stable tool like `find_skill` could look up a
procedure on demand. We could also list common tools and let agents look up
the rest. Each option needs to keep repo and client boundaries intact.

Where the code runs matters. Brain Dongle can compute a plan from inputs.
The worktree may live on a different machine. Any script that changes it would
need the client's usual checks and permissions for that host, worktree and
request. Passing tests grants no permission to act.

## A small test for later

Use a synthetic billing repo. Give the same model the lesson alone, then
the lesson plus the planning function in fresh sessions. Try a new schema,
a dirty client and an unrelated edit. Compare correct plans, missed stop
conditions, tool calls and corrections. If a short lesson works just as well
at the same cost, skip the script.

## Reading and code

- [NeoCognition](https://neocognition.io/blog/continual-learning-is-world-modeling)
  describes how facts about an environment, local rules and programs fit together.
- [SkillWeaver](https://github.com/OSU-NLP-Group/SkillWeaver/blob/main/skillweaver/knowledge_base/knowledge_base.py)
  stores Python functions alongside test history and notes.
- [Agent Skill Induction](https://github.com/zorazrw/agent-skill-induction/blob/main/asi/induce/induce_actions.py)
  generates functions and tests from past runs, then restores the old file
  when verification fails. Both projects work with browsers.
