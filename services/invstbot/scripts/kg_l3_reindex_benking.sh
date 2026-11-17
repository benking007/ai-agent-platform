#!/bin/bash
# L3 语义判定重抽：清空 sha256 强制全部重抽 benking(user 15) 文档，触发 LLM 相关性判定
set -a
. /etc/myfund-prod.env
set +a
cd /root/workspace/ai-agent-platform/services/invstbot
export MYFUND_ALLOW_PROD_DB_NAME=1
export PYTHONUNBUFFERED=1
.venv/bin/python - <<'PY'
import os, time, json
os.environ.setdefault("MYFUND_ALLOW_PROD_DB_NAME", "1")
from app.db import get_conn
from app.knowledge import reindex_user_documents
uid = 15
start = time.time()
with get_conn() as conn:
    before = conn.execute("SELECT (SELECT COUNT(*) FROM knowledge_entity WHERE user_id=?) e, (SELECT COUNT(*) FROM knowledge_edge WHERE user_id=? AND rel_type='co_occur') c, (SELECT COUNT(*) FROM knowledge_doc WHERE user_id=? AND relation_pending=1) p", (uid, uid, uid)).fetchone()
    conn.execute("UPDATE knowledge_doc SET sha256='' WHERE user_id=? AND status='done'", (uid,))
print("BEFORE: entities=%s co_occur=%s pending=%s" % (before["e"], before["c"], before["p"]), flush=True)
summary = reindex_user_documents(uid)
print("REINDEX:", json.dumps(summary), flush=True)
with get_conn() as conn:
    after = conn.execute("SELECT (SELECT COUNT(*) FROM knowledge_entity WHERE user_id=?) e, (SELECT COUNT(*) FROM knowledge_edge WHERE user_id=? AND rel_type='co_occur') c, (SELECT COUNT(*) FROM knowledge_edge WHERE user_id=? AND rel_type='co_occur' AND relation_checked=1) checked, (SELECT COUNT(*) FROM knowledge_edge WHERE user_id=? AND rel_type='co_occur' AND relation_note IS NOT NULL AND relation_note<>'') noted, (SELECT COUNT(*) FROM knowledge_doc WHERE user_id=? AND relation_pending=1) p, (SELECT COUNT(*) FROM knowledge_doc WHERE user_id=? AND status='failed') f", (uid, uid, uid, uid, uid, uid)).fetchone()
    # relation_type 分布
    types = conn.execute("SELECT relation_type AS t, COUNT(*) n FROM knowledge_edge WHERE user_id=? AND rel_type='co_occur' AND relation_checked=1 GROUP BY relation_type ORDER BY n DESC", (uid,)).fetchall()
    print("AFTER: entities=%s co_occur=%s checked=%s noted=%s pending=%s failed=%s elapsed=%.0fs" % (after["e"], after["c"], after["checked"], after["noted"], after["p"], after["f"], time.time()-start), flush=True)
    print("REL_TYPES:", [dict(x) for x in types], flush=True)
PY
