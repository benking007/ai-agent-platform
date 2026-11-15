"""Freeze owned upload markers into bounded, run-private attachment objects."""
from __future__ import annotations
import json
import logging
import mimetypes
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time

from app import config
from app.db import get_conn,transaction_scope
from app.uploads import ALLOWED_EXTS,IMAGE_EXTS,UPLOAD_ID_RE,resolve_upload_path,sanitize_filename
from .contracts import validate
from .store import EngineConflict

log=logging.getLogger(__name__)
_MARKER=re.compile(r'\[(图片附件|文件附件)[:：]\s*([^\]\n]+)\]')
_MAX_ATTACHMENTS=16


class AttachmentError(EngineConflict):
    def __init__(self,code,source_id=None):
        self.source_id=source_id if source_id and UPLOAD_ID_RE.fullmatch(source_id) else None
        super().__init__(code)


def record_rejection(error,*,user_id,bot_id,run_id):
    """Invoke after the failed build transaction rolls back; metadata only."""
    from app.screen_badcase_store import record_harness_badcase
    log.warning('harness_attachment_rejected run=%s code=%s',run_id,error.code)
    return record_harness_badcase('harness_attachment','intent_parse','validation',error.code,
        surface='mybot_local',user_id=user_id,trace_id=f'agim-input-{run_id}',
        tool_input={'bot_id':bot_id,'run_id':run_id,'source_id':error.source_id,'diagnostic_code':error.code})


def _owned_upload(raw_path,user_id):
    # Extract the opaque UUID first. Never open, glob or resolve a caller's
    # absolute path. Only the server's own upload resolver may choose a file.
    name=str(raw_path).rsplit('/',1)[-1]
    stem,separator,ext=name.rpartition('.')
    if not separator or not UPLOAD_ID_RE.fullmatch(stem) or ext.lower() not in ALLOWED_EXTS:
        raise AttachmentError('ATTACHMENT_NOT_AVAILABLE')
    path=resolve_upload_path(stem,user_id)
    if path is None or not path.is_file() or os.path.abspath(str(raw_path))!=str(path):
        raise AttachmentError('ATTACHMENT_NOT_AVAILABLE',stem)
    return stem,path,ext.lower()


def _read_upload(path,source_id,user_id,maximum):
    # Directory and final component are both no-follow, so swapping a symlink
    # after the resolver check cannot turn a read into arbitrary local access.
    base=Path(config.UPLOAD_DIR).resolve()/str(int(user_id))
    flags=os.O_RDONLY|getattr(os,'O_NOFOLLOW',0)|getattr(os,'O_NONBLOCK',0)
    try:directory=os.open(base,flags|getattr(os,'O_DIRECTORY',0))
    except OSError as exc:raise AttachmentError('ATTACHMENT_NOT_AVAILABLE',source_id) from exc
    try:
        descriptor=os.open(path.name,flags,dir_fd=directory)
        with os.fdopen(descriptor,'rb') as stream:
            info=os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size>maximum:
                raise AttachmentError('ATTACHMENT_TOO_LARGE',source_id)
            raw=stream.read(maximum+1)
    except OSError as exc:raise AttachmentError('ATTACHMENT_NOT_AVAILABLE',source_id) from exc
    finally:os.close(directory)
    if not raw or len(raw)>maximum:raise AttachmentError('ATTACHMENT_TOO_LARGE',source_id)
    return raw


def _extract(raw,ext,maximum,source_id,timeout):
    with tempfile.TemporaryDirectory(prefix='invstbot-attachment-') as temporary:
        source=Path(temporary)/('source.'+ext);target=Path(temporary)/'content.txt'
        source.write_bytes(raw)
        try:
            result=subprocess.run([sys.executable,str(Path(__file__).with_name('attachments_decode.py')),str(source),ext,str(target),str(maximum)],
                stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=max(.1,min(20,timeout)),check=False)
            meta=json.loads(result.stdout) if len(result.stdout)<4096 else {}
            if result.returncode or not meta.get('ok'):raise AttachmentError(meta.get('code','ATTACHMENT_UNREADABLE'),source_id)
            with target.open('rb') as stream:content=stream.read(maximum+1)
            if not content or len(content)>maximum:raise AttachmentError('ATTACHMENT_EXPANSION_LIMIT',source_id)
            content.decode('utf-8')
            return content,bool(meta.get('truncated'))
        except AttachmentError:raise
        except subprocess.TimeoutExpired as exc:raise AttachmentError('ATTACHMENT_PARSE_TIMEOUT',source_id) from exc
        except (OSError,ValueError) as exc:
            raise AttachmentError('ATTACHMENT_UNREADABLE',source_id) from exc


def freeze_attachments(store,**kwargs):
    with transaction_scope():return _freeze_attachments(store,**kwargs)


def _freeze_attachments(store,*,user_id,bot_id,run_id,text,supports_images,maximum=None,historical=False):
    """No runtime paths/URLs: only opaque, explicitly granted BlobRefs survive.

    Original bytes remain immutable alongside the complete extracted text.
    Platform parser page/row limits are recorded in ``truncated``; native uses a
    bounded first excerpt and a local paginated reader for ``content_ref``.
    """
    maximum=min(int(maximum or store.max_blob_bytes),store.max_blob_bytes,int(config.UPLOAD_MAX_BYTES))
    refs=[];by_id={};deadline=time.monotonic()+30
    for match in _MARKER.finditer(str(text or '')):
        label,raw=match.groups()
        path_text,_,supplied_name=raw.partition(' 名称:')
        source_id,path,ext=_owned_upload(path_text.strip(),int(user_id))
        if source_id in by_id:continue
        if len(refs)>=_MAX_ATTACHMENTS:raise AttachmentError('ATTACHMENT_COUNT_LIMIT',source_id)
        with get_conn() as conn:
            row=conn.execute("SELECT title,mime FROM library_item WHERE user_id=? AND storage_key=? AND (source='upload' OR (source='bot' AND bot_id=?)) ORDER BY CASE WHEN bot_id=? THEN 0 ELSE 1 END,id DESC LIMIT 1",
                (int(user_id),source_id,int(bot_id),int(bot_id))).fetchone()
        if row is None:raise AttachmentError('ATTACHMENT_NOT_AVAILABLE',source_id)
        name=sanitize_filename(supplied_name or row['title'] or path.name)
        raw_bytes=_read_upload(path,source_id,user_id,maximum)
        image=ext in IMAGE_EXTS
        if image and (not supports_images or ext=='gif'):
            raise AttachmentError('MODEL_IMAGE_UNSUPPORTED',source_id)
        mime={'png':'image/png','jpg':'image/jpeg','jpeg':'image/jpeg','webp':'image/webp','pdf':'application/pdf'}.get(ext)
        mime=mime or mimetypes.guess_type('file.'+ext)[0] or 'application/octet-stream'
        # Read/validate all bytes before publishing. The outer build transaction
        # rolls back every object/grant if one attachment cannot be accepted.
        content=None;partial=False
        if not image:
            remaining=deadline-time.monotonic()
            if remaining<=0:raise AttachmentError('ATTACHMENT_PROCESSING_LIMIT',source_id)
            content,partial=_extract(raw_bytes,ext,maximum,source_id,remaining)
        with get_conn() as conn:
            used=conn.execute("SELECT COALESCE(SUM(bytes_count),0) AS total FROM invstbot_gateway_object WHERE user_id=? AND run_id=?",(user_id,run_id)).fetchone()['total']
        if used+len(raw_bytes)+len(content or b'')>store.max_run_bytes-1024*1024:
            raise AttachmentError('ATTACHMENT_TOTAL_LIMIT',source_id)
        original=store.publish_blob(user_id,bot_id,run_id,'artifact',raw_bytes,key='attachment-original:'+source_id)
        extracted=store.publish_blob(user_id,bot_id,run_id,'artifact',content,key='attachment-content:'+source_id) if content is not None else None
        attachment=validate('AttachmentRef',{'source_id':source_id,'name':name,'mime':mime,'kind':'image' if image else 'pdf' if ext=='pdf' else 'text',
            'original_ref':original,'content_ref':extracted,'truncated':partial,'historical':historical})
        refs.append(attachment);by_id[source_id]=attachment
    def replace(match):
        # All occurrences have been revalidated above, including continued turn
        # supplements. No user-supplied local path is left in model input text.
        raw=match.group(2).partition(' 名称:')[0].strip()
        source_id,_,_=_owned_upload(raw,int(user_id))
        return '[附件：'+by_id[source_id]['name']+'，source_id='+source_id+']'
    return _MARKER.sub(replace,str(text or '')),refs


def historical_images(store,*,user_id,bot_id,run_id,session_id,current_refs,supports_images):
    """Re-authorize only still-owned old images from this exact Bot/session.

    A historical reference is optional input: missing/deleted/out-of-budget
    sources are omitted, and the Native working view removes their image bytes.
    Prior BlobRefs are never blindly re-granted or accepted from the runtime.
    """
    if not supports_images or len(current_refs)>=_MAX_ATTACHMENTS:return []
    with get_conn() as conn:
        rows=conn.execute("SELECT DISTINCT r.id,r.user_message FROM mybot_run r JOIN invstbot_harness_binding b ON b.run_id=r.id AND b.user_id=r.user_id AND b.bot_id=r.bot_id WHERE b.session_id=? AND r.user_id=? AND r.bot_id=? AND r.id<? ORDER BY r.id DESC LIMIT 32",
            (session_id,int(user_id),int(bot_id),int(run_id))).fetchall()
    known={ref['source_id'] for ref in current_refs};examined=set(known);out=[]
    for row in rows:
        for match in _MARKER.finditer(str(row['user_message'] or '')):
            if len(known)>=_MAX_ATTACHMENTS:return out
            raw=match.group(2).partition(' 名称:')[0].strip()
            try:
                source,path,ext=_owned_upload(raw,int(user_id))
                if source in examined or ext not in {'png','jpg','jpeg','webp'}:continue
                examined.add(source)
                size=path.stat().st_size
                if size>min(store.max_blob_bytes,int(config.UPLOAD_MAX_BYTES)):continue
                with get_conn() as conn:
                    used=conn.execute('SELECT COALESCE(SUM(bytes_count),0) AS total FROM invstbot_gateway_object WHERE user_id=? AND run_id=?',(user_id,run_id)).fetchone()['total']
                if used+size>store.max_run_bytes-1024*1024:continue
                _,refs=_freeze_attachments(store,user_id=user_id,bot_id=bot_id,run_id=run_id,text=match.group(0),supports_images=True,historical=True)
                out.extend(refs);known.add(source)
            except (AttachmentError,OSError):
                # No bytes were granted. Native does not have permission to
                # fetch the previous run's object as a fallback.
                continue
    return out
