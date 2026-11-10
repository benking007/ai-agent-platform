"""Exit codes a task child uses to report outcomes other than plain success or failure.

Values follow sysexits.h so they do not collide with ordinary failure codes.
The scheduler maps them to cron_logs statuses; any other non-zero code is ``failed``.
"""
from __future__ import annotations

EXIT_PARTIAL = 75
EXIT_SKIPPED_CONFIG = 78

PARTIAL_STATUS = "partial"
SKIPPED_CONFIG_STATUS = "skipped_config"

STATUS_BY_EXIT_CODE = {
    EXIT_PARTIAL: PARTIAL_STATUS,
    EXIT_SKIPPED_CONFIG: SKIPPED_CONFIG_STATUS,
}
