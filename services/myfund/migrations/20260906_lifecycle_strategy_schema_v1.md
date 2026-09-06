# Lifecycle and strategy schema v1 migration note

This release does not require MySQL DDL or data backfill. Policy metadata is stored
inside `automation_task.definition` JSON and strategy schema metadata is stored
inside `strategy_revision.definition_json`.

Compatibility defaults applied at read time:

- missing `lifecycle_schema_version` means lifecycle schema v1;
- missing `completion_policy` means `any_terminal`;
- missing strategy `schema_version` means strategy definition schema v1;
- existing `daily HH:MM`, interval, and five-field cron strings remain valid.

New or rewritten automation definitions persist `lifecycle_schema_version: 1` and
`completion_policy: "any_terminal"` unless the caller explicitly selects another
supported completion policy. New strategy revisions persist `schema_version: 1`.

No production write is needed for rollout. A future offline backfill may make the
implicit defaults explicit, but must preserve the values above and is not part of
this release.
