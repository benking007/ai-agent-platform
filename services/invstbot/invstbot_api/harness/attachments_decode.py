"""Bounded local document decoder. Only the platform invokes this subprocess."""
from __future__ import annotations
import json
from pathlib import Path
import sys
import zipfile


def decode(source: Path,ext: str,target: Path,maximum: int):
    # Existing extractors preserve GB18030/text decoding, PDF page numbers and
    # the platform's PDF300/Office200 row limits. They receive a private staged
    # copy, never a path taken from user text.
    sys.path.insert(0,str(Path(__file__).resolve().parents[3]/'myfund'))
    from app.uploads import _EXTRACTORS
    extractor=_EXTRACTORS.get(ext)
    if extractor is None:return {'ok':False,'code':'ATTACHMENT_FORMAT_UNSUPPORTED'}
    if ext in {'xlsx','docx','pptx'}:
        try:
            with zipfile.ZipFile(source) as archive:
                if sum(entry.file_size for entry in archive.infolist())>32*1024*1024:
                    return {'ok':False,'code':'ATTACHMENT_EXPANSION_LIMIT'}
        except (OSError,zipfile.BadZipFile):return {'ok':False,'code':'ATTACHMENT_UNREADABLE'}
    try:text,error=extractor(source)
    except Exception:return {'ok':False,'code':'ATTACHMENT_UNREADABLE'}
    if error or not text or not text.strip():return {'ok':False,'code':'ATTACHMENT_UNREADABLE'}
    raw=text.strip().encode('utf-8')
    if len(raw)>maximum:return {'ok':False,'code':'ATTACHMENT_EXPANSION_LIMIT'}
    target.write_bytes(raw)
    partial=('仅解析前 300 页' in text or '仅展开前 200 行' in text)
    return {'ok':True,'truncated':partial,'bytes':len(raw)}


if __name__=='__main__':
    # Wall time is also enforced by the parent. Linux production additionally
    # limits CPU/address space; macOS keeps its native virtual-memory layout.
    if sys.platform.startswith('linux'):
        import resource
        resource.setrlimit(resource.RLIMIT_AS,(512*1024*1024,512*1024*1024))
        resource.setrlimit(resource.RLIMIT_CPU,(15,15))
    try:result=decode(Path(sys.argv[1]),sys.argv[2],Path(sys.argv[3]),int(sys.argv[4]))
    except Exception:result={'ok':False,'code':'ATTACHMENT_UNREADABLE'}
    print(json.dumps(result,separators=(',',':')))
