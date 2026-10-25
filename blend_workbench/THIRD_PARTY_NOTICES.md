# Sources, licenses and adaptation boundary

## Blend Workbench

The add-on's Python and local host code and original workflow skills are licensed
under **GPL-3.0-or-later**. Full license text is included as `LICENSE`. This is an
independent Blender add-on, not an official Mixar or Tripo product. No Mixar brand
assets, hosted backend, credentials or credit mechanism are included.

## Mixar reference

- Repository: https://github.com/Mixar-AI/mixar-app
- Examined commit: `39b9d276ed82a254c5a91515b1953f9401f687d1`
- Copyright in referenced material: **2026 Adeveda Enterprises Private Limited**
- License of the copied guide: **GPL-3.0-or-later** (per-file SPDX header).
- Exact source: `src/scripts/mixar/modules/scene_graph/AGENT_TOOLS.md`.
- A verbatim copy is retained in `references/mixar-scene-graph.md`.
- `skills/scene-inspection/SKILL.md` adapts its hierarchy-first traversal advice
  into standard Blender `bpy` guidance. The adaptation is marked in the file.
- The asynchronous design was informed by the public main-thread dispatcher in
  `modules/common/agent_execution/handlers.py`; no dispatcher code was copied.
- Version 0.2's scene-isolated conversation store and operation receipts were
  informed by `modules/common/agent_history/ARCHITECTURE.md` and
  `modules/common/agent_execution/journal.py` at the same pinned commit.
  They are new local implementations, not copies of Mixar's authenticated sync,
  SQLite operation ledger, retry protocol or remote agent backend.
- Version 0.3's viewport capture was informed by
  `modules/agent_bubble/ui/operators/pane_capture_ops.py` (GPL-2.0-or-later) and
  `modules/space_mixie_chat/ui/operators/screenshot_ops.py` (GPL-3.0-or-later)
  at the same commit, copyright 2026 Adeveda Enterprises Private Limited.
  In particular, Blender 5's media_type must be switched to IMAGE before PNG,
  then restored together with resolution/percentage/output settings in finally.
  The new image packing, per-session references and provider streaming adapters
  are local implementations; no Mixar authentication or attachment upload code
  is used.

- Version 0.4's task/checkpoint design was informed by
  `modules/space_mixie_chat/core/checkpoint_backend.py`,
  `modules/space_mixie_chat/core/checkpoint_budget.py` and
  `modules/space_mixie_chat/ui/operators/checkpoint_ops.py` at the same pinned
  commit (GPL-3.0-or-later, copyright 2026 Adeveda Enterprises Private Limited).
  The local state machine, owner/checksum manifests, explicit visual-acceptance
  gates and exclusion of undone attempts from model context are new code.
  No Mixar remote rewind API, private agent backend or checkpoint code is bundled.

The examined repository tree contains **no `SKILL.md` skill packs**. Its chat
formatting mentions `load_skill`, but that does not expose the skill bodies.
Consequently this distribution does **not** claim to contain Mixar's original
private/hosted skills. The four other bundled skills are original local guidance.
Additional user-supplied skill directories can be selected explicitly.

## Tripo Studio connector

- Project: https://github.com/GrinZero/tripo-studio-plugin
- Installed connector verified: **0.3.11**, build **20261018103742**.
- Its installed package metadata declares **MIT**.
- The connector executable and its workbench are **external dependencies**, not
  redistributed in this ZIP. We start the user's installed Node MCP connector and
  host the HTML returned by its `resources/read` endpoint in an opaque-origin
  sandbox. Its original visible branding and version remain intact.
- No Studio cookie extraction or authentication implementation is bundled. Account
  sessions, task durability, quotes and paid confirmations are owned by the
  existing connector. Normal Studio usage limits and billing remain in force.

## Other interoperability references

- Codex noninteractive mode: https://developers.openai.com/codex/noninteractive
- Codex app-server: https://developers.openai.com/codex/app-server
- Claude Code CLI: https://code.claude.com/docs/en/cli-reference
- Claude streaming input: https://code.claude.com/docs/en/agent-sdk/streaming-vs-single-mode
- OpenAI image inputs: https://developers.openai.com/api/docs/guides/images-vision
- OpenAI SSE: https://developers.openai.com/api/docs/guides/streaming-responses
- OpenAI Structured Outputs: https://developers.openai.com/api/docs/guides/structured-outputs
- Anthropic SSE: https://platform.claude.com/docs/en/build-with-claude/streaming
- MCP Apps: https://modelcontextprotocol.io/docs/extensions/apps

Provider binaries, models and services are separate installations/services with
their own terms. No provider SDK code is bundled.
