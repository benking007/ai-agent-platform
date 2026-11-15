"""One control owner per database, independent of Uvicorn API replicas."""
from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
import tempfile
import threading

from . import config
from .db import get_conn, _is_mysql_conn


class ControlProcessLock:
    def __init__(self):
        self.connection=None; self.context=None; self.file=None; self.name=None
        self.mutex=threading.RLock()

    def acquire(self):
        self.context=get_conn(); self.connection=self.context.__enter__()
        if _is_mysql_conn(self.connection):
            database=self.connection.execute("SELECT DATABASE()").fetchone()[0]
            self.name="invstbot-control:"+hashlib.sha256(str(database).encode()).hexdigest()[:40]
            if self.connection.execute("SELECT GET_LOCK(?,0)",(self.name,)).fetchone()[0]!=1:
                self.close(); raise RuntimeError("Another combined/control process owns this database")
        else:
            import fcntl
            self.context.__exit__(None,None,None)
            self.context=None; self.connection=None
            identity=str(Path(config.DB_PATH).resolve())
            path=Path(tempfile.gettempdir())/("invstbot-control-"+hashlib.sha256(identity.encode()).hexdigest()+".lock")
            self.file=path.open("a+")
            try: fcntl.flock(self.file.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            except OSError:
                self.close(); raise RuntimeError("Another combined/control process owns this database") from None
        return self

    def owned(self):
        with self.mutex:
            if self.name:
                return self.connection.execute("SELECT IS_USED_LOCK(?)=CONNECTION_ID()",(self.name,)).fetchone()[0]==1
            return self.file is not None

    async def watch(self):
        while True:
            await asyncio.sleep(1)
            if not await asyncio.to_thread(self.owned):
                raise RuntimeError("Control process database ownership lost")

    def close(self):
        with self.mutex: self._close()

    def _close(self):
        if self.name and self.connection:
            try: self.connection.execute("SELECT RELEASE_LOCK(?)",(self.name,))
            except Exception: pass
            self.name=None
        if self.file:
            self.file.close(); self.file=None
        if self.context:
            self.context.__exit__(None,None,None); self.context=None; self.connection=None


def validate_split_schema():
    from .service_commands import validate_schema
    with get_conn() as conn:
        validate_schema(conn)
        conn.execute("SELECT id,enabled,token_version FROM user LIMIT 0")
        conn.execute("SELECT run_id,executor_version,phase,fencing_token FROM mybot_turn_state LIMIT 0")
        conn.execute("SELECT run_id,runtime_backend,billing_owner FROM invstbot_harness_run LIMIT 0")
        conn.execute("SELECT balance,reserved FROM user_point_account LIMIT 0")
