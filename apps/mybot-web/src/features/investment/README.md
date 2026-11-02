# Account investment sidebar

The sidebar starts collapsed. At widths above 720px it is a fixed third column that reduces the chat width; at phone widths it opens as a right-side modal drawer. Watchlist and preference maintenance always use separate dialogs on both layouts. Existing chat state stays mounted.

Watchlist management uses myfund's canonical `/api/watchlist`, group, quote, fund NAV and local search APIs with the mybot JWT. The stock/fund split preserves myfund's treatment of listed ETFs and OTC funds. No price history or sparklines are fabricated. Missing quotes are displayed as unavailable.

Visible quotes refresh every 15 seconds in the sidebar and management dialog. Polling pauses in hidden tabs, resumes on visibility/focus/reconnection, cancels when the view closes or its group changes, and never overlaps a pending request. While a management dialog is open, the covered sidebar pauses and immediately reloads quotes on return. Background quote updates retain the list, search, scroll position and last successful prices on request failure. Provider delays (including Hong Kong's 15-minute delay) and fund NAV publication schedules still apply.

Watchlist controls stay outside the list scroll container; table column headers are sticky inside that container. Both the lazy loading shell and loaded dialog reserve the same dimensions.

The four optional preference fields are stored per account in `user_investment_profile`, created by the existing SQLite/MySQL schema initialization. They do not modify language, theme, agent persona, or individual bots. `/api/user/investment-context` provides the sidebar summary; the read-only `get_user_investment_context` bot tool reads the same latest account data across all watchlist groups, with bounded pagination. Preference text is returned as tool data, never appended to system instructions.

For local QA, `?demo=1&investment-demo=1` provides in-memory watchlists and preferences. `investment-error=context` and `investment-error=save` exercise failure states. These fixtures are excluded from production.

Instrument details open from sidebar/watchlist/search names through `InstrumentDetailsProvider`. Query parameters preserve the existing chat route and allow authenticated deep links. The mounted watchlist preserves its group, search and scroll state beneath the nested dialog. Ask Bot only appends a draft, including the selected research perspective, and never sends it. Membership is account-scoped across groups, matching canonical watchlist uniqueness.

`/api/instruments/detail`, `/quote`, `/history`, `/membership` separate quote latency from research/history. Covered sidebar/list quote polling pauses while details are open; visible detail quotes reuse the 15-second poller. History range changes abort previous requests and never show an old curve under a failed new range. Partial source failures preserve independent sections and retry controls. Public-fund NAV never falls back to mirror data. See `design/instrument-detail/fin-data-mapping.md` for definitions, source boundaries and unavailable specialist metrics.
