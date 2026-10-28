# -*- coding: utf-8 -*-
"""对话附件：校验 / 落盘 / id→绝对路径映射（防路径穿越）。"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Iterable, List, Optional

from fastapi import HTTPException

from . import config

IMAGE_EXTS = frozenset({"png", "jpg", "jpeg", "webp", "gif"})
# 头像落盘扩展名的查找顺序；只认固定文件名 avatar.<ext>，禁止目录穿越。
AVATAR_LOOKUP_EXTS = ("jpg", "jpeg", "png", "gif", "webp")
PUBLIC_AVATAR_URL = "/api/user/avatar"
AVATAR_MAX_BYTES = 5 * 1024 * 1024
FILE_EXTS = frozenset({"pdf", "txt", "md", "csv", "xlsx", "xls", "doc", "docx", "json", "tsv", "pptx"})
ALLOWED_EXTS = IMAGE_EXTS | FILE_EXTS
# 对外可见的支持范围说明（错误提示用）
SUPPORTED_FILE_LABEL = "md、txt、csv、tsv、json、pdf、doc、docx、xls、xlsx、pptx"
UPLOAD_ID_RE = re.compile(r"^[0-9a-f]{32}$")
IMAGE_MARKER_RE = re.compile(r"\[图片附件[:：]")
IMAGE_PATH_RE = re.compile(r"\[图片附件[:：]\s*([^\]\n]+)\]")
CONTENT_TYPE_EXT = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
    "application/pdf": "pdf",
    "text/plain": "txt",
    "text/markdown": "md",
    "text/csv": "csv",
    "application/json": "json",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.ms-excel": "xls",
}


def ensure_upload_dir() -> Path:
    dest = Path(config.UPLOAD_DIR)
    dest.mkdir(parents=True, exist_ok=True)
    return dest.resolve()


def sanitize_filename(name: Optional[str]) -> str:
    base = os.path.basename(str(name or "file")).strip() or "file"
    return re.sub(r"[^\w.\-()\u4e00-\u9fff]+", "_", base)[:200]


def ext_from_name(name: Optional[str]) -> str:
    suffix = Path(str(name or "")).suffix.lower().lstrip(".")
    return suffix


def _sniff_ext(data: bytes) -> Optional[str]:
    """按 magic byte 识别常见图片 / PDF；无法识别返回 None。"""
    if not data:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "gif"
    if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "webp"
    if data.startswith(b"%PDF"):
        return "pdf"
    return None


def classify_upload(
    filename: Optional[str],
    content_type: Optional[str],
    data: Optional[bytes] = None,
) -> tuple[str, str]:
    """返回 (kind, ext)。非法类型抛 400。有内容时校验 magic byte。"""
    ext = ext_from_name(filename)
    if ext not in ALLOWED_EXTS:
        guessed = CONTENT_TYPE_EXT.get((content_type or "").split(";")[0].strip().lower(), "")
        ext = guessed
    if ext not in ALLOWED_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"暂不支持该文件格式，仅支持图片与 {SUPPORTED_FILE_LABEL}",
        )
    if data and ext in IMAGE_EXTS | {"pdf"}:
        sniffed = _sniff_ext(data)
        if sniffed is None:
            raise HTTPException(status_code=400, detail="文件内容与声明类型不符")
        if sniffed == "jpg" and ext in {"jpg", "jpeg"}:
            pass
        elif sniffed != ext:
            ext = sniffed
    kind = "image" if ext in IMAGE_EXTS else "file"
    return kind, ext


def _user_upload_dir(user_id: int) -> Path:
    """返回用户专属上传目录；用户 ID 统一转为数字目录名，避免目录穿越。"""
    # user_id 来自已通过 JWT 鉴权并从数据库加载的用户记录，不接受客户端路径。
    return ensure_upload_dir() / str(int(user_id))


def save_bytes(
    data: bytes,
    filename: Optional[str],
    content_type: Optional[str],
    user_id: int,
) -> dict:
    """校验并写入 uploads/{user_id}/{uuid}.{ext}，返回上传元数据。"""
    if not data:
        raise HTTPException(status_code=400, detail="文件为空")
    max_bytes = int(config.UPLOAD_MAX_BYTES)
    if len(data) > max_bytes:
        raise HTTPException(status_code=413, detail="文件超过 20MB 上限")
    kind, ext = classify_upload(filename, content_type, data)
    dest_dir = _user_upload_dir(user_id)
    dest_dir.mkdir(parents=True, exist_ok=True)
    file_id = uuid.uuid4().hex
    rel = f"{file_id}.{ext}"
    dest = dest_dir / rel
    dest.write_bytes(data)
    return {
        "ok": True,
        "id": file_id,
        "filename": sanitize_filename(filename),
        "ext": ext,
        "size": len(data),
        "path": f"{dest_dir.name}/{rel}",
        "kind": kind,
    }


def _avatar_extension(filename: Optional[str], content_type: Optional[str]) -> str:
    """校验头像类型并返回落盘扩展名；头像只允许常见图片格式。"""
    ext = ext_from_name(filename)
    if ext in IMAGE_EXTS:
        return ext
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    if mime.startswith("image/"):
        mapped = CONTENT_TYPE_EXT.get(mime, "")
        if mapped in IMAGE_EXTS:
            return mapped
    raise HTTPException(status_code=415, detail="头像仅支持 jpg、jpeg、png、gif、webp 图片")


def save_avatar_bytes(
    data: bytes,
    filename: Optional[str],
    content_type: Optional[str],
    user_id: int,
) -> str:
    """把头像覆盖保存到 uploads/{user_id}/avatar.{ext}，返回绝对路径。"""
    if not data:
        raise HTTPException(status_code=422, detail="头像文件不能为空")
    if len(data) > AVATAR_MAX_BYTES:
        raise HTTPException(status_code=413, detail="头像文件超过 5MB 上限")
    ext = _avatar_extension(filename, content_type)
    sniffed = _sniff_ext(data)
    if sniffed is None or sniffed not in IMAGE_EXTS:
        raise HTTPException(status_code=400, detail="头像文件内容不是合法图片")
    if sniffed == "jpg" and ext in {"jpg", "jpeg"}:
        pass
    elif sniffed != ext:
        ext = sniffed
    dest_dir = _user_upload_dir(user_id)
    dest_dir.mkdir(parents=True, exist_ok=True)
    temporary = dest_dir / f".avatar-{uuid.uuid4().hex}.tmp"
    destination = dest_dir / f"avatar.{ext}"
    try:
        temporary.write_bytes(data)
        for old_ext in IMAGE_EXTS:
            old = dest_dir / f"avatar.{old_ext}"
            if old != destination and old.is_file():
                old.unlink()
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            temporary.unlink()
    return str(destination.resolve())


def resolve_avatar_path(user_id: int) -> Optional[Path]:
    """只读 uploads/{user_id}/avatar.<ext>；不存在或越界返回 None。"""
    dest_dir = _user_upload_dir(int(user_id)).resolve()
    root_dir = ensure_upload_dir()
    try:
        dest_dir.relative_to(root_dir)
    except ValueError:
        return None
    for ext in AVATAR_LOOKUP_EXTS:
        candidate = dest_dir / f"avatar.{ext}"
        resolved = candidate.resolve()
        try:
            resolved.relative_to(dest_dir)
        except ValueError:
            continue
        if resolved.is_file():
            return resolved
    return None


def media_visible_path(src: Path) -> Path:
    """返回模型可读的本地图片路径（自建 runtime 直接读上传目录，不再拷贝）。"""
    return src


def resolve_upload_path(file_id: str, user_id: int) -> Optional[Path]:
    """仅接受 32 位 hex id，在用户目录内查找 {id}.*。穿越/缺失返回 None。"""
    raw = str(file_id or "").strip().lower()
    if not UPLOAD_ID_RE.match(raw):
        return None
    root_dir = ensure_upload_dir()
    dest_dir = _user_upload_dir(user_id)
    matches = [p for p in dest_dir.glob(f"{raw}.*") if p.is_file()]
    if len(matches) != 1:
        return None
    resolved = matches[0].resolve()
    try:
        resolved.relative_to(dest_dir.resolve())
        dest_dir.resolve().relative_to(root_dir)
    except ValueError:
        return None
    return resolved


def resolve_owned_path(raw_path: str, user_id: Optional[int]) -> Optional[Path]:
    """把正文里出现的绝对路径限定在 uploads/<user_id>/ 内，越界返回 None。

    正文中的 ``[图片附件：…]``/``[文件附件：…]`` 任何人都能手写，路径归属必须由
    服务端按当前用户校验。这里只做路径包含判断、不探测文件是否存在，因此
    对他人目录的探测得到的响应与"文件不存在"一致，不泄露存在性。
    user_id 为 None 时退回到上传根目录（仅供无用户语境的内部调用）。
    """
    text = str(raw_path or "").strip()
    if not text:
        return None
    try:
        resolved = Path(text).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    root = ensure_upload_dir()
    base = root
    if user_id is not None:
        try:
            base = _user_upload_dir(user_id).resolve()
            base.relative_to(root)
        except (TypeError, ValueError, OSError):
            return None
    try:
        resolved.relative_to(base)
    except ValueError:
        return None
    return resolved


def owned_image_paths(message: str, user_id: Optional[int]) -> List[str]:
    """正文里属于当前用户上传目录的图片标记路径（去重、保序）。"""
    out: List[str] = []
    for match in IMAGE_PATH_RE.finditer(message or ""):
        raw = match.group(1).strip()
        if not raw or raw in out:
            continue
        if resolve_owned_path(raw, user_id) is not None:
            out.append(raw)
    return out


def message_has_image_marker(message: str, user_id: Optional[int] = None) -> bool:
    """给了 user_id 则只认本人目录内的图片标记；否则仅按标记形状判断（legacy）。"""
    if user_id is None:
        return bool(IMAGE_MARKER_RE.search(message or ""))
    return bool(owned_image_paths(message, user_id))


def attachments_have_image(
    attachments: Optional[Iterable[dict]], user_id: Optional[int] = None
) -> bool:
    for item in attachments or []:
        kind = (item.get("kind") if isinstance(item, dict) else getattr(item, "kind", "")) or ""
        if str(kind).lower() == "image":
            return True
        file_id = (item.get("id") if isinstance(item, dict) else getattr(item, "id", "")) or ""
        if user_id is None:
            continue
        path = resolve_upload_path(str(file_id), user_id)
        if path and path.suffix.lower().lstrip(".") in IMAGE_EXTS:
            return True
    return False


def apply_attachments(
    message: str, attachments: Optional[List[dict]], user_id: int
) -> tuple[str, bool]:
    """把 attachments id 映射成绝对路径标记，拼进 message。

    返回 (prompt, has_image)。id 不存在或非法 → 400。
    路径只由服务端拼接，客户端不能传入任意 path。
    """
    text = message or ""
    # 用户手写的标记只在指向本人目录时才算"带图"；他人路径不触发 vision 路由。
    has_image = message_has_image_marker(text, user_id)
    if not attachments:
        return text, has_image
    lines: List[str] = []
    for raw in attachments:
        item = raw if isinstance(raw, dict) else raw.model_dump()
        file_id = str(item.get("id") or "").strip()
        path = resolve_upload_path(file_id, user_id)
        if path is None:
            raise HTTPException(status_code=400, detail="附件不存在或非法")
        kind = str(item.get("kind") or "").lower()
        if not kind:
            kind = "image" if path.suffix.lower().lstrip(".") in IMAGE_EXTS else "file"
        name = sanitize_filename(item.get("name") or path.name)
        if kind == "image":
            visible = media_visible_path(path)
            lines.append(f"[图片附件：{visible}]")
            has_image = True
        else:
            lines.append(f"[文件附件：{path} 名称:{name}]")
    if not lines:
        return text, has_image
    prefix = text.rstrip()
    joined = "\n".join(lines)
    prompt = f"{prefix}\n\n{joined}" if prefix else joined
    return prompt, has_image


_MARKER_LINE_RE = re.compile(r"^\s*\[(?:图片附件|文件附件)[:：][^\]]*\]\s*$")


def visible_user_text(message: str) -> str:
    """去掉附件标记行，留给路由、简报和气泡。路径不进入用户可见正文。"""
    kept = [
        line
        for line in str(message or "").splitlines()
        if not _MARKER_LINE_RE.match(line)
    ]
    return "\n".join(kept).strip()


def attachment_marker_block(message: str) -> str:
    """收集正文里的图片/文件标记，供模型侧拼回。"""
    return "\n".join(
        line.strip()
        for line in str(message or "").splitlines()
        if _MARKER_LINE_RE.match(line)
    )


# ---------------------------------------------------------------------------
# 文件附件正文展开（给模型阅读，不进入存储与前端展示）
# ---------------------------------------------------------------------------

TEXT_INLINE_EXTS = frozenset({"txt", "md", "csv", "tsv", "json"})
FILE_MARK_RE = re.compile(r"\[文件附件[:：]\s*([^\]\s]+)(?:\s+名称:([^\]]*))?\]")
INLINE_MAX_CHARS = 60_000
INLINE_TOTAL_MAX_CHARS = 120_000
# 单条消息最多展开的附件数（API 每条消息最多挂 8 个附件，留一倍余量），
# 同一路径只解析一次；PDF 只读前 N 页——都是为了让解析成本与请求体大小成比例。
INLINE_MAX_FILES = 16
PDF_MAX_PAGES = 300


def _decode_text_bytes(raw: bytes) -> Optional[str]:
    for encoding in ("utf-8", "gb18030", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


def _extract_text_file(path: Path) -> tuple[str, str]:
    try:
        raw = path.read_bytes()
    except OSError:
        return "", "文件读取失败"
    text = _decode_text_bytes(raw)
    if text is None:
        return "", "文件编码无法识别"
    return text, ""


def _extract_pdf(path: Path) -> tuple[str, str]:
    try:
        from pypdf import PdfReader
    except ImportError:  # pragma: no cover - 依赖缺失时降级为提示
        return "", "PDF 解析组件缺失"
    try:
        reader = PdfReader(str(path))
        pages: List[str] = []
        total_pages = len(reader.pages)
        for index, page in enumerate(reader.pages):
            if index >= PDF_MAX_PAGES:
                pages.append(f"…（PDF 共 {total_pages} 页，仅解析前 {PDF_MAX_PAGES} 页）")
                break
            try:
                page_text = page.extract_text() or ""
            except Exception:  # noqa: BLE001 - 单页失败不放弃整份文件
                page_text = ""
            body = page_text.strip()
            if body:
                pages.append(f"[第{index + 1}页]\n{body}")
        return "\n\n".join(pages), ""
    except Exception as exc:  # noqa: BLE001
        return "", f"PDF 解析失败（{exc.__class__.__name__}）"


def _extract_docx(path: Path) -> tuple[str, str]:
    try:
        import docx
    except ImportError:  # pragma: no cover
        return "", "Word 解析组件缺失"
    try:
        document = docx.Document(str(path))
        blocks = [p.text.strip() for p in document.paragraphs if p.text and p.text.strip()]
        for table in document.tables:
            for row in table.rows:
                cells = [cell.text.strip() for cell in row.cells]
                if any(cells):
                    blocks.append(" | ".join(cells))
        return "\n".join(blocks), ""
    except Exception as exc:  # noqa: BLE001
        return "", f"Word 解析失败（{exc.__class__.__name__}）"


def _extract_xlsx(path: Path) -> tuple[str, str]:
    try:
        import openpyxl
    except ImportError:  # pragma: no cover
        return "", "Excel 解析组件缺失"
    try:
        workbook = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001
        return "", f"Excel 解析失败（{exc.__class__.__name__}）"
    chunks: List[str] = []
    try:
        for sheet in workbook.worksheets:
            lines = [f"[工作表] {sheet.title}"]
            for row in sheet.iter_rows(values_only=True):
                cells = ["" if value is None else str(value) for value in row]
                if any(cell.strip() for cell in cells):
                    lines.append(" | ".join(cells).rstrip(" |"))
                if len(lines) >= 201:
                    lines.append("…（该工作表仅展开前 200 行）")
                    break
            chunks.append("\n".join(lines))
    except Exception as exc:  # noqa: BLE001
        return "", f"Excel 解析失败（{exc.__class__.__name__}）"
    finally:
        try:
            workbook.close()
        except Exception:  # noqa: BLE001 - 关闭失败不影响已解析内容
            pass
    return "\n\n".join(chunks), ""


def _extract_xls(path: Path) -> tuple[str, str]:
    """旧版 Excel（.xls）。xlrd 2.x 仅支持 xls，正好互补 openpyxl。"""
    try:
        import xlrd
    except ImportError:  # pragma: no cover
        return "", "Excel(xls) 解析组件缺失"
    try:
        book = xlrd.open_workbook(str(path), on_demand=True)
    except Exception as exc:  # noqa: BLE001
        return "", f"Excel(xls) 解析失败（{exc.__class__.__name__}）"
    chunks: List[str] = []
    try:
        for sheet in book.sheets():
            lines = [f"[工作表] {sheet.name}"]
            for row_index in range(min(sheet.nrows, 200)):
                cells = [
                    str(sheet.cell_value(row_index, col)).strip()
                    for col in range(sheet.ncols)
                ]
                if any(cells):
                    lines.append(" | ".join(cells).rstrip(" |"))
            if sheet.nrows > 200:
                lines.append("…（该工作表仅展开前 200 行）")
            chunks.append("\n".join(lines))
    except Exception as exc:  # noqa: BLE001
        return "", f"Excel(xls) 解析失败（{exc.__class__.__name__}）"
    finally:
        try:
            book.release_resources()
        except Exception:  # noqa: BLE001 - 释放失败不影响已解析内容
            pass
    return "\n\n".join(chunks), ""


def _extract_doc(path: Path) -> tuple[str, str]:
    """旧版 Word（.doc）：调用系统 antiword（apt install antiword）。"""
    binary = shutil.which("antiword")
    if not binary:
        return "", "doc 解析组件缺失（服务器未安装 antiword），可另存为 docx 后重传"
    command = [binary]
    mapping = Path("/usr/share/antiword/UTF-8.txt")
    if mapping.is_file():
        command += ["-m", "UTF-8.txt"]
    command.append(str(path))
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            timeout=20,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return "", "doc 解析超时"
    except OSError:
        return "", "doc 解析失败"
    if proc.returncode != 0:
        return "", "doc 解析失败（文件可能损坏或加密）"
    text = proc.stdout.decode("utf-8", errors="replace")
    return text, ""


_EXTRACTORS = {
    "txt": _extract_text_file,
    "md": _extract_text_file,
    "csv": _extract_text_file,
    "tsv": _extract_text_file,
    "json": _extract_text_file,
    "pdf": _extract_pdf,
    "docx": _extract_docx,
    "xlsx": _extract_xlsx,
    "xls": _extract_xls,
    "doc": _extract_doc,
}
UNSUPPORTED_FILE_HINT = f"支持范围为 {SUPPORTED_FILE_LABEL}。"


def _inline_block(path: Path, budget: int) -> str:
    """把单个附件转成可注入 prompt 的文本块。"""
    ext = path.suffix.lower().lstrip(".")
    extractor = _EXTRACTORS.get(ext)
    if extractor is None:
        return f"（{ext or '该'} 格式暂不支持自动解析，仅提供文件名，{UNSUPPORTED_FILE_HINT}）"
    text, error = extractor(path)
    if error:
        return f"（{error}，未能读取正文。）"
    text = text.strip()
    if not text:
        return "（文件内容为空。）"
    truncated = len(text) > budget
    if truncated:
        text = text[:budget]
    tail = f"\n…（内容过长，仅展开前 {budget} 字符）" if truncated else ""
    return f"--- 文件内容开始 ---\n{text}\n--- 文件内容结束 ---{tail}"


def expand_file_attachments(
    prompt: str,
    *,
    max_chars: int = INLINE_MAX_CHARS,
    user_id: Optional[int] = None,
    max_files: int = INLINE_MAX_FILES,
) -> str:
    """把 ``[文件附件：路径 名称:x]`` 标记展开为附带正文的文本，供模型直接阅读。

    只展开当前用户上传目录内的文件（给 user_id 时；否则退回上传根，防路径穿越）；
    越界、不存在、解析失败或超预算时保留标记并附说明。同一路径只展开一次，
    最多展开 max_files 个。展开结果仅用于 LLM 侧 prompt，不写回存储与前端展示。
    """
    text = str(prompt or "")
    if "[文件附件" not in text:
        return text
    remaining = max(0, int(max_chars))
    expanded: set[Path] = set()

    def _replace(match: "re.Match[str]") -> str:
        nonlocal remaining
        raw_path = (match.group(1) or "").strip()
        name = (match.group(2) or "").strip() or Path(raw_path).name
        marker = f"[文件附件：{raw_path} 名称:{name}]"
        resolved = resolve_owned_path(raw_path, user_id)
        if resolved is None or resolved in expanded or not resolved.is_file():
            return marker
        if len(expanded) >= max(0, int(max_files)):
            return f"{marker}\n（附件数量已达上限，该文件未展开。）"
        if remaining <= 0:
            return f"{marker}\n（附件总量已达上限，该文件未展开。）"
        expanded.add(resolved)
        block = _inline_block(resolved, remaining)
        remaining -= len(block)
        return f"{marker}\n{block}"

    return FILE_MARK_RE.sub(_replace, text)
