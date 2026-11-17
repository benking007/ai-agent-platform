"""Opt-in channel users for caller-generated client identities (Step A).

Identity is ``client:{install_id}:{client_ref}``, falling back to
``install:{install_id}`` only when client_ref is None or empty. Hash the exact
UTF-8 bytes with SHA-256 (no trimming or case folding): external_id_hash is the
full lowercase hex digest; username is ``ch-`` plus its first 20 characters;
account_kind is ``ch_client``. display_name is the stored installation nickname.
Only hash-prefix previews are stored in external_id_masked, never raw IDs.
The existing auth._NO_PASSWORD_MARK prevents password login.

Canonical anchor is the installation: ``install:{install_id}`` is the stable
identity of one skill install (it is persisted in the client credentials file),
so callers must anchor channel users on install_id. ``client_ref`` is an
optional per-call value — today it is the watch idempotency key, which may
change on every newly created watch — so it is recorded only as a sub-identity
and must never be treated as a stable user-level anchor.

The caller owns the transaction: user and mapping upserts commit or roll back
together with registration/watch creation. Missing refs map to the non-NULL
empty key, so repeated fallback registrations cannot create multiple mappings.
This does not claim, merge, bill, or grant permissions to any identity, and
does not change the separate SkillPay weak-registration path.
"""

from __future__ import annotations

import hashlib
import os
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from .auth import _NO_PASSWORD_MARK


def enabled() -> bool:
    return os.environ.get("MYFUND_CHANNEL_IDENTITY", "off").strip().lower() in {
        "1",
        "true",
        "on",
        "yes",
    }


def identity_for(install_id: str, client_ref: str | None = None) -> str:
    """Use the exact validated identifiers; None and empty mean installation."""
    return (
        f"client:{install_id}:{client_ref}" if client_ref else f"install:{install_id}"
    )


def ensure_channel_identity(
    conn: Any,
    install_id: str,
    client_ref: str | None = None,
    display_name: str | None = None,
) -> int | None:
    """Idempotently upsert a user and mapping inside the caller's transaction."""
    # Defense in depth for future callers: off means no hashing, SQL or logging.
    if not enabled():
        return None

    identity = identity_for(install_id, client_ref)
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    masked = "ins#" + hashlib.sha256(install_id.encode("utf-8")).hexdigest()[:6] + "…"
    if client_ref:
        masked += (
            "/cli#" + hashlib.sha256(client_ref.encode("utf-8")).hexdigest()[:6] + "…"
        )
    now = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")
    # The existing unique external_id_hash index arbitrates concurrent inserts.
    conn.execute(
        "INSERT INTO `user` (username, password_hash, role, account_kind, "
        "external_id_hash, external_id_masked, display_name, last_seen_at) "
        "VALUES (?, ?, 'user', 'ch_client', ?, ?, ?, ?) "
        "ON DUPLICATE KEY UPDATE last_seen_at = VALUES(last_seen_at), "
        "id = LAST_INSERT_ID(id)",
        ("ch-" + digest[:20], _NO_PASSWORD_MARK, digest, masked, display_name, now),
    )
    # Current read is required when the caller already established a repeatable-
    # read snapshot before a concurrent transaction inserted the same identity.
    user_id = int(
        conn.execute(
            "SELECT id FROM `user` WHERE external_id_hash = ? FOR UPDATE", (digest,)
        ).fetchone()[0]
    )
    conn.execute(
        "INSERT INTO ext_channel_identity "
        "(install_id, client_ref, user_id, created_at, last_seen_at) "
        "VALUES (?, ?, ?, ?, ?) ON DUPLICATE KEY UPDATE "
        "last_seen_at = VALUES(last_seen_at)",
        (install_id, client_ref or "", user_id, now, now),
    )
    return user_id
