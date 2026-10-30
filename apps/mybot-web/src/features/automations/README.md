# Automation and notification editors

The workflow designer, contract, parameter controls, schedule helpers, and channel binding forms are migrated from `apps/myfund-web/src`. Keep these schemas aligned when updating the myfund editor. Data-interface and factor catalogues retain their original source metadata.

Local adapters use mybot's language/theme preferences and JWT, and call the same-origin backend. Task reads/writes use bot-scoped editor endpoints; notification channels remain account-scoped. All feature code is lazy-loaded from the schedule page or account menu.

The task modal receives the selected bot's color tokens explicitly because it is portalled to `document.body`. Account channel management has its own neutral appearance and is opened from the user menu; task editors offer a shortcut to the same account settings. Channels never receive a bot id. The signed Feishu OAuth state remembers the mybot completion surface without accepting a client-supplied redirect URL.

`editorState.js` preserves legacy task types, custom intervals and unrelated parameters during edits. Explicit prompt/workflow conversion changes the saved graph. The backend retains ownership checks, task versions and existing state-transition validation.
