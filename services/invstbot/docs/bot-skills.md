# Bot skills — phase one

Implemented in the shared myfund service; no separate runtime or deployment service is required.

## Ownership and entry points

- mybot → Bot settings → Skills opens a dialog following that Bot's accent color. Users see only their Bot's private skills. They can upload a ZIP, generate a draft using the configured mybot model, create/edit text, review, activate/disable, delete, and activate a previous reviewed version.
- myfund → Skills administration lists official skills from `services/invstbot/skills/` as 官方. Each one is 默认全开 for every bot, including packages with `scripts/`, unless it is 黑名单屏蔽. The page names `services/invstbot/config/bot_skill_denylist.txt` and `MYFUND_BOT_SKILL_DENYLIST`. “查看开放状态” calls the bundled import endpoint: an open skill confirms availability, and a deny-listed skill returns 409. That action does not create a registry row or a per-bot allowlist.
- Non-official shared registry skills, including skill-creator, still use assignment modes: all Bots, all except selected Bots, and selected Bots only. The assignment control says it does not change official directory skills. An empty include list grants no access; an empty exclude list permits all Bots. Changes take effect on subsequent catalogue/resource reads, including skill-creator. Legacy `*` / ID lists remain readable. Administrator auth is enforced on every shared API. The manual review queue is unchanged.
- Existing myfund `skills-files` editing and non-mybot `list_skills/read_skill` remain available. For **mybot**, every official skill under `services/invstbot/skills/` is available to **all bots by default**. No per-bot allowlist and no shared-registry import is required. `scripts/` (and other text helpers such as `.py`) are part of the package and are not a reason to skip the skill or strip files. Untrusted ZIP uploads still reject scripts.
- Withhold an official skill from every bot by listing its directory name, or its `SKILL.md` frontmatter `name`, in `services/invstbot/config/bot_skill_denylist.txt` (one name per line, `#` comments, case-insensitive). Override the file path with `MYFUND_BOT_SKILL_DENYLIST`. A missing file denies nothing. Deny-list hits stay out of the bot catalogue and cannot be read. A legacy shared-registry row with the same name no longer grants or restricts bot access.
- “查看开放状态” does not copy an official skill into the registry and does not strip `scripts/`. It confirms the skill is already open to every bot, or returns 409 when the name is deny-listed. ZIP uploads into the registry still reject scripts. Non-official shared skills still use assignment modes: all bots, all except selected bots, and selected bots only.
- `skill-creator` is initially seeded as a release-reviewed shared version. Administrators can edit it through the same review pipeline, reassign or disable it; its reserved identity cannot be deleted/recreated to reset the decision. It is disclosed on user turns. Its draft tools cannot activate packages or modify permissions. It can list/read/edit only the current Bot's private drafts. Draft writes are denied on peer/system/scheduled turns.

## Package and lifecycle

Standard `SKILL.md` YAML frontmatter (`name`, `description`) with optional text resources. ZIP accepts either root `SKILL.md` or a single matching named directory. Registry uploads support UTF-8 `.md`, `.txt`, `.csv`, `.json`, `.yaml`, `.yml`; scripts, HTML, binaries, encrypted ZIPs, links, hidden/unsafe paths and executable frontmatter extensions are unsupported on that upload path. Official skills under `services/invstbot/skills/` are not uploaded this way and may keep `scripts/`.

Limits: 2 MB ZIP; 256 KB expanded text; 96 KB per file; 48 files; bounded path depth and decompression ratio. Review admission is limited to 10 pending reviews per account and 20 shared reviews, with transactional MySQL account locks. Current per-scope-owner/Bot quota is 50 private skills per Bot, 200 shared skills, and 30 versions per skill. Uploads are never extracted to disk or executed. Packages are stored as immutable JSON text in SQLite/MySQL with a SHA-256 hash over files and required tools. `allowed-tools` is a request, not an authorization grant.

`draft → queued → reviewing → passed / blocked / manual`

Saving edits creates a version; the currently published version and its reviewed name/description remain unchanged. Optimistic base-version checks reject stale edits (MySQL additionally locks the package). Activation binds a specific reviewed version. A modified hash cannot be activated or loaded. Deletion of a Bot cleans up its private package versions, policies, and related audit entries.

## Review and failure behavior

1. Archive/format checks happen before a draft is accepted.
2. Deterministic whole-package checks include credential-like literals, instruction overrides, dynamic execution/install patterns, sensitive paths, invisible controls and missing local references. External links are recorded as review findings, never fetched.
3. The durable review worker calls the configured mybot model with **no tools**, submitting all files/metadata as untrusted evidence. It requires structured decisions and file/line evidence. Provider errors, malformed results, uncertainty or timeout do not pass: status becomes `manual`.
4. Administrators can inspect all files in a manual ticket and record an evidence-based approval reason. Deterministic blockers cannot be overridden. Users cannot approve their own packages.

The worker is started and stopped with the existing application lifespan. Queue state is persisted; expired 3-minute review leases can be claimed after a crash. Conditional claims and unique review tokens prevent a stale worker from publishing another worker's result. Reports carry the scanner rule version. Scanning reduces risk; it does not prove that natural-language instructions are safe. Runtime controls remain authoritative.

## Runtime boundaries

A per-turn catalogue combines official filesystem skills (all bots, minus the deny-list), assigned shared versions, and that Bot's enabled private versions. Only metadata is injected at first. `read_skill` loads the selected version; `read_skill_resource` reads exact package-member paths on demand, including `scripts/` for official skills. Registry reads check ownership/assignment, enabled state, status, tool availability and hash again. Official skills are read from `services/invstbot/skills/` at request time and are not gated by a per-bot assignment. IDs disambiguate same-name skills. No generic filesystem or execution tool is exposed.

The effective tool surface is the platform turn allowlist intersected with an optional exact-name Bot policy. Existing Bots initially retain platform defaults for compatibility. Tool-policy configuration is administrator-only at `PUT /api/admin/skill-registry/bots/{bot_id}/policy`. The user Skills dialog has no tool-permission editor, and the former user write endpoint is removed. Existing policies remain enforced; users retain read-only capability status for skill creation. Policies cannot add unknown/platform-forbidden tools; connector credentials and IM/email authorization remain enforced by their existing handlers.

Enforcement occurs in the initial tool surface, **after dynamic MCP registration**, and at both `agent_runtime._run_handler` and `agent_tool_registry.invoke_tool`. Permission revocation affects subsequent calls in an already running turn. Skill activation never grants tools.

Phase one has no delegated authority envelope: Bots with custom tool policies cannot invoke peer/expert/subagent delegation to bypass restrictions. Unrestricted legacy Bots retain existing behavior. Automatic capability-based collaboration routing and arbitrary script execution are phase two work.

Audit rows record draft changes, review completion, activation/disable/deletion, resource reads, policy changes and denied tools. They do not store raw credential contents or tool response bodies.

## Deployment and validation

- Install backend dependencies (`PyYAML==6.0.3` added); schema initialization creates the four skill tables and indexes on both configured database engines. No hand-written migration is needed.
- Ensure the configured mybot model is usable for draft generation and semantic review. Missing model configuration fails closed into manual review. There is no fallback to automatically approved packages.
- Deploy both web builds for the new mybot dialog and myfund admin panel. The shared React UI under `apps/shared/skills` is consumed by both builds, with React deduplicated in Vite.
- Tests use an isolated SQLite database and mocked model/delivery providers; no real mail, IM or market order is sent. MySQL schema is generated and inspected but requires deployment-environment verification.
- `?demo=1&skills-live=1` is an explicit development-only hook to use a disposable local API for skill UI QA while retaining the surrounding demo chat. It is excluded from production with the existing demo loader.
