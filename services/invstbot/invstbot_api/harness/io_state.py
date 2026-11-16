"""Root-wide uncertainty guard; a checkpoint is not proof an I/O never sent."""
from __future__ import annotations


def has_unresolved_io(conn, run_id):
    model = conn.execute("SELECT 1 FROM invstbot_model_attempt WHERE run_id=? AND status IN ('sending','unknown') LIMIT 1", (int(run_id),)).fetchone()
    tool = conn.execute("SELECT 1 FROM invstbot_gateway_call WHERE run_id=? AND kind='tool' AND status IN ('accepted','running','recovering','uncertain','unknown') LIMIT 1", (int(run_id),)).fetchone()
    return bool(model or tool)
