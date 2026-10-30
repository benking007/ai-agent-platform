# Account investment sidebar

The sidebar starts collapsed. At widths above 720px it is a fixed third column that reduces the chat width; at phone widths it opens as a right-side modal drawer. Watchlist and preference maintenance always use separate dialogs on both layouts. Existing chat state stays mounted.

Watchlist management uses myfund's canonical `/api/watchlist`, group, quote, fund NAV and local search APIs with the mybot JWT. The stock/fund split preserves myfund's treatment of listed ETFs and OTC funds. No price history or sparklines are fabricated. Missing quotes are displayed as unavailable.

The four optional preference fields are stored per account in `user_investment_profile`, created by the existing SQLite/MySQL schema initialization. They do not modify language, theme, agent persona, or individual bots. `/api/user/investment-context` provides the sidebar summary; the read-only `get_user_investment_context` bot tool reads the same latest account data across all watchlist groups, with bounded pagination. Preference text is returned as tool data, never appended to system instructions.

For local QA, `?demo=1&investment-demo=1` provides in-memory watchlists and preferences. `investment-error=context` and `investment-error=save` exercise failure states. These fixtures are excluded from production.
