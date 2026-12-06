"""Agent 双向文件附件桥接：聊天附件出站暂存、ACP 产物自动登记、MCP data URI/工作区/公网 HTTPS 入站登记。"""

from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence
from urllib.parse import unquote, urljoin, urlsplit
from uuid import uuid4

import asyncio
import base64
import binascii
import httpx
import json
import mimetypes
import os
import re
import shutil
import tempfile
import time

from src.files.service import get_file_service

from .images import _ensure_public_https_host

if TYPE_CHECKING:
    from .service import AgentService

MAX_AGENT_FILE_BYTES = 50 * 1024 * 1024
MAX_AGENT_FILES_PER_CALL = 8
RELAY_FILE_TTL_SECONDS = 7 * 86400
_CLEANUP_INTERVAL_SECONDS = 3600.0
_last_relay_file_cleanup_at = 0.0

_DATA_URI_RE = re.compile(
    r"^data:([a-z0-9][a-z0-9.+-]*/[a-z0-9][a-z0-9.+-]*)((?:;[^;,=]+=[^;,]+)*);base64,(.+)$",
    re.IGNORECASE | re.DOTALL,
)
_FILENAME_STAR_RE = re.compile(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')([^;\r\n]+)")
_FILENAME_RE = re.compile(r'filename\s*=\s*"?([^";\r\n]+)"?', re.IGNORECASE)


def sanitize_filename(raw: Optional[str], fallback: str = "attachment.bin") -> str:
    """规范化单段文件名，保留中文等 Unicode 字符并拦截路径穿越。"""
    name = str(raw or "").strip()
    if name:
        name = name.replace("\\", "/").rsplit("/", 1)[-1]
        name = re.sub(r'[\x00-\x1f\x7f<>:"|?*]', "_", name).strip(" .")
    if not name or name in {".", ".."}:
        name = fallback
    encoded = name.encode("utf-8")
    if len(encoded) > 120:
        stem, dot, ext = name.rpartition(".")
        if dot and stem and len(ext.encode("utf-8")) <= 20:
            budget = max(16, 120 - len(ext.encode("utf-8")) - 1)
            stem = stem.encode("utf-8")[:budget].decode("utf-8", errors="ignore").rstrip(" .")
            name = f"{stem or 'file'}.{ext}"
        else:
            name = encoded[:120].decode("utf-8", errors="ignore").rstrip(" .") or fallback
    return name


def _prune_relay_files(folder: Path, *, now: Optional[float] = None) -> int:
    global _last_relay_file_cleanup_at
    current = time.time() if now is None else now
    if now is None and current - _last_relay_file_cleanup_at < _CLEANUP_INTERVAL_SECONDS:
        return 0
    _last_relay_file_cleanup_at = current
    if not folder.is_dir():
        return 0
    removed = 0
    cutoff = current - RELAY_FILE_TTL_SECONDS
    for entry in folder.rglob("*"):
        try:
            if entry.is_file() and entry.stat().st_mtime < cutoff:
                entry.unlink(missing_ok=True)
                removed += 1
        except OSError:
            continue
    return removed


def _effective_limit_bytes(file_service: Any, *, cap: Optional[int] = MAX_AGENT_FILE_BYTES) -> int:
    store_cfg = getattr(getattr(file_service, "store", None), "config", None)
    max_mib = int(getattr(store_cfg, "max_file_mib", 50) or 50)
    limit = max_mib * 1024 * 1024
    return min(limit, cap) if cap is not None else limit


def _file_uri_to_path(uri: str) -> Path:
    parsed = urlsplit(uri)
    if parsed.scheme.lower() != "file":
        raise ValueError(f"不支持的资源 URI 协议：{uri}")
    if parsed.netloc and parsed.netloc.lower() not in {"", "localhost"}:
        raise ValueError(f"拒绝访问远程主机 file URI：{uri}")
    raw_path = unquote(parsed.path)
    if len(raw_path) >= 3 and raw_path[0] == "/" and raw_path[2] == ":":
        raw_path = raw_path[1:]
    return Path(raw_path)


def _decode_data_file_uri(reference: str, max_bytes: int) -> tuple[bytes, str, str]:
    match = _DATA_URI_RE.match(reference.strip())
    if not match:
        raise ValueError("无效的 data:<mime>;base64,... 文件 URI")
    mime_type = match.group(1).strip().lower()
    params_raw = match.group(2) or ""
    compact = re.sub(r"\s+", "", match.group(3))
    if len(compact) > (max_bytes * 4 // 3) + 16:
        raise ValueError(f"附件超过 {max_bytes // (1024 * 1024)} MiB 大小限制")
    try:
        data = base64.b64decode(compact, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("附件 base64 数据无效") from exc
    if not data:
        raise ValueError("附件数据为空")
    if len(data) > max_bytes:
        raise ValueError(f"附件超过 {max_bytes // (1024 * 1024)} MiB 大小限制")

    hinted_name = ""
    for item in params_raw.split(";"):
        if "=" not in item:
            continue
        key, val = item.split("=", 1)
        if key.strip().lower() in {"name", "filename"}:
            hinted_name = unquote(val.strip().strip('"'))
            break
    ext = mimetypes.guess_extension(mime_type) or ".bin"
    if ext == ".jpe":
        ext = ".jpg"
    filename = sanitize_filename(hinted_name, fallback=f"attachment{ext}")
    if "." not in filename and ext:
        filename = f"{filename}{ext}"
    return data, filename, mime_type


def _filename_from_disposition(header: str) -> str:
    if not header:
        return ""
    star = _FILENAME_STAR_RE.search(header)
    if star:
        return unquote(star.group(1).strip().strip('"'))
    plain = _FILENAME_RE.search(header)
    if plain:
        return plain.group(1).strip()
    return ""


async def _fetch_https_file(url: str, max_bytes: int) -> tuple[bytes, str, str]:
    current = url.strip()
    async with httpx.AsyncClient(follow_redirects=False, timeout=30.0, trust_env=False) as client:
        for _ in range(4):
            await asyncio.to_thread(_ensure_public_https_host, current)
            async with client.stream("GET", current) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location", "").strip()
                    if not location:
                        raise ValueError("远程文件重定向缺少目标地址")
                    current = urljoin(current, location)
                    continue
                if response.status_code != 200:
                    raise ValueError(f"下载远程文件失败：HTTP {response.status_code}")
                buf = bytearray()
                async for chunk in response.aiter_bytes():
                    buf.extend(chunk)
                    if len(buf) > max_bytes:
                        raise ValueError(f"远程文件超过 {max_bytes // (1024 * 1024)} MiB 大小限制")
                if not buf:
                    raise ValueError("远程文件内容为空")
                mime_raw = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                disp_name = _filename_from_disposition(response.headers.get("content-disposition", ""))
                url_name = unquote(urlsplit(current).path.rstrip("/").rsplit("/", 1)[-1])
                mime_type = mime_raw or mimetypes.guess_type(disp_name or url_name)[0] or "application/octet-stream"
                ext = mimetypes.guess_extension(mime_type) or ".bin"
                filename = sanitize_filename(disp_name or url_name, fallback=f"download{ext}")
                return bytes(buf), filename, mime_type
    raise ValueError("远程文件重定向次数过多")


def _resolve_sandbox_fetcher_python(service: "AgentService") -> Optional[Path]:
    override = os.environ.get("MUSEAI_ACP_PYTHON", "").strip()
    if override:
        p = Path(override).expanduser()
        if p.is_file():
            return p
    cmd = str(getattr(getattr(service, "config", None), "acp_command", "") or "").strip()
    if not cmd:
        return None
    cmd_path = Path(cmd).expanduser()
    candidates = [
        cmd_path.parent / "python",
        cmd_path.parent / "python3",
        cmd_path.parent / ".venv" / "bin" / "python",
        cmd_path.parent / ".venv" / "bin" / "python3",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


async def _fetch_sandbox_file(
    service: "AgentService",
    reference: str,
    max_bytes: int,
    *,
    timeout: float = 180.0,
) -> tuple[bytes, str, str]:
    cleaned = reference.strip()
    if cleaned.startswith("workspace/"):
        cleaned = "sandbox://" + cleaned
    if not (cleaned.startswith("sandbox://") or cleaned.startswith("/media/raw/")):
        raise ValueError(f"不支持的云端沙箱路径：{reference}")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("云端沙箱路径包含非法控制字符")
    rel = cleaned[len("sandbox://") :] if cleaned.startswith("sandbox://") else cleaned
    if any(part == ".." for part in unquote(rel.split("?", 1)[0]).replace("\\", "/").split("/")):
        raise ValueError("云端沙箱路径禁止包含上级目录跳转")

    python_bin = await asyncio.to_thread(_resolve_sandbox_fetcher_python, service)
    if python_bin is None:
        raise ValueError("未找到可用的 museai-acp Python 运行时，无法拉取 sandbox:// 文件")

    acp_env = dict(getattr(getattr(service, "config", None), "acp_env", None) or {})
    env = {**os.environ, **acp_env}

    tmp_dir = Path(await asyncio.to_thread(tempfile.mkdtemp, prefix="maibot-sandbox-fetch-"))
    try:
        dest = tmp_dir / "artifact.bin"
        proc = await asyncio.create_subprocess_exec(
            str(python_bin),
            "-m",
            "museai_acp.fetch_sandbox",
            cleaned,
            str(dest),
            "--max-bytes",
            str(max_bytes),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except TimeoutError as exc:
            proc.kill()
            await proc.communicate()
            raise RuntimeError(f"从云端沙箱拉取文件超时（>{timeout:g}s）：{cleaned}") from exc

        out_text = stdout.decode("utf-8", errors="replace").strip()
        err_text = stderr.decode("utf-8", errors="replace").strip()
        meta: Dict[str, Any] = {}
        if out_text:
            try:
                meta = json.loads(out_text.splitlines()[-1])
            except json.JSONDecodeError:
                meta = {}
        if proc.returncode != 0 or not meta.get("ok"):
            reason = str(meta.get("error") or err_text[-300:] or f"exit={proc.returncode}")
            raise RuntimeError(f"从云端沙箱拉取文件失败：{reason}")
        if not dest.is_file():
            raise RuntimeError("云端沙箱拉取完成但本地目标文件缺失")
        data = await asyncio.to_thread(dest.read_bytes)
        if not data:
            raise ValueError("云端沙箱文件内容为空")
        if len(data) > max_bytes:
            raise ValueError(f"云端沙箱文件超过 {max_bytes // (1024 * 1024)} MiB 大小限制")
        filename = sanitize_filename(str(meta.get("filename") or cleaned.rsplit("/", 1)[-1]))
        mime_type = (
            str(meta.get("mime_type") or "").split(";", 1)[0].strip().lower()
            or mimetypes.guess_type(filename)[0]
            or "application/octet-stream"
        )
        return data, filename, mime_type
    finally:
        await asyncio.to_thread(shutil.rmtree, tmp_dir, True)


def _resolve_workspace_file(service: "AgentService", reference: str, max_bytes: int) -> tuple[bytes, str, str]:
    workspace = service.workspace.resolve()
    raw_ref = reference.strip()
    candidate = _file_uri_to_path(raw_ref) if raw_ref.lower().startswith("file:") else (workspace / Path(raw_ref).expanduser())
    resolved = candidate.resolve()
    if not resolved.is_relative_to(workspace):
        raise ValueError("附件必须位于当前 Agent 工作目录内")
    if not resolved.is_file():
        raise ValueError(f"找不到工作区附件：{reference}")
    size = resolved.stat().st_size
    if size <= 0:
        raise ValueError(f"工作区附件为空：{resolved.name}")
    if size > max_bytes:
        raise ValueError(f"工作区附件超过 {max_bytes // (1024 * 1024)} MiB 大小限制")
    data = resolved.read_bytes()
    mime_type = mimetypes.guess_type(resolved.name)[0] or "application/octet-stream"
    return data, sanitize_filename(resolved.name), mime_type


async def resolve_outbound_files(
    service: "AgentService",
    caller: str,
    references: Sequence[str],
) -> List[Dict[str, Any]]:
    """普通聊天 -> 外接 Agent：解析聊天 file_ref，确保本地缓存并暂存到工作区供 ACP 读取。"""
    if isinstance(references, str) or not all(isinstance(ref, str) and ref.strip() for ref in references):
        raise ValueError("files 必须是非空文件引用组成的列表")
    if not references:
        return []
    if len(references) > MAX_AGENT_FILES_PER_CALL:
        raise ValueError(f"单次最多附带 {MAX_AGENT_FILES_PER_CALL} 个文件")

    file_service = get_file_service()
    file_service.require_enabled()
    max_bytes = _effective_limit_bytes(file_service, cap=MAX_AGENT_FILE_BYTES)
    folder = service.workspace / "relay_files" / "outbound"
    await asyncio.to_thread(_prune_relay_files, service.workspace / "relay_files")

    staged: List[Dict[str, Any]] = []
    for raw_ref in references:
        file_ref = raw_ref.strip()
        asset = await file_service.ensure(file_ref, caller)
        blob_path = await asyncio.to_thread(file_service.store.path, asset.file_ref)

        def stage_one(src: Path = blob_path, name: str = asset.name, mime: str = asset.mime_type, ref: str = asset.file_ref) -> Dict[str, Any]:
            if not src.is_file():
                raise ValueError(f"附件缓存文件不存在：{ref}")
            size = src.stat().st_size
            if size <= 0:
                raise ValueError(f"附件内容为空：{name}")
            if size > max_bytes:
                raise ValueError(f"附件 {name} 超过 {max_bytes // (1024 * 1024)} MiB 大小限制")
            safe_name = sanitize_filename(name, fallback=f"{ref[:8]}.bin")
            folder.mkdir(parents=True, exist_ok=True)
            dest = folder / f"{uuid4().hex[:8]}_{safe_name}"
            shutil.copy2(src, dest)
            resolved_mime = (mime or "").strip() or mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
            return {
                "file_ref": ref,
                "name": safe_name,
                "mime_type": resolved_mime,
                "size": size,
                "path": str(dest),
            }

        staged.append(await asyncio.to_thread(stage_one))
    return staged


async def resolve_inbound_files(
    service: "AgentService",
    target: str,
    references: Sequence[str],
) -> List[Dict[str, Any]]:
    """外接 Agent -> 普通聊天（MCP agent_talk）：校验并登记为目标聊天附件，返回 file_ref 列表。"""
    if isinstance(references, str) or not all(isinstance(ref, str) and ref.strip() for ref in references):
        raise ValueError("files 必须是非空文件引用组成的列表")
    if not references:
        return []
    if len(references) > MAX_AGENT_FILES_PER_CALL:
        raise ValueError(f"单次最多回传 {MAX_AGENT_FILES_PER_CALL} 个文件")

    file_service = get_file_service()
    file_service.require_enabled()
    max_bytes = _effective_limit_bytes(file_service, cap=MAX_AGENT_FILE_BYTES)

    registered: List[Dict[str, Any]] = []
    for raw_ref in references:
        ref = raw_ref.strip()
        lowered = ref.lower()
        if lowered.startswith("data:"):
            data, filename, mime_type = await asyncio.to_thread(_decode_data_file_uri, ref, max_bytes)
        elif lowered.startswith(("https://", "http://")):
            data, filename, mime_type = await _fetch_https_file(ref, max_bytes)
        elif lowered.startswith(("sandbox://", "/media/raw/")):
            data, filename, mime_type = await _fetch_sandbox_file(service, ref, max_bytes)
        else:
            try:
                data, filename, mime_type = await asyncio.to_thread(_resolve_workspace_file, service, ref, max_bytes)
            except ValueError:
                if ref.startswith("workspace/") and await asyncio.to_thread(_resolve_sandbox_fetcher_python, service):
                    data, filename, mime_type = await _fetch_sandbox_file(service, "sandbox://" + ref, max_bytes)
                else:
                    raise
        asset = await file_service.create(target, filename, data, mime_type)
        registered.append({
            "file_ref": asset.file_ref,
            "name": asset.name,
            "mime_type": asset.mime_type,
            "size": asset.size,
        })
    return registered


async def ingest_acp_resource_file(
    service: "AgentService",
    target: str,
    content: Dict[str, Any],
) -> Dict[str, Any]:
    """将 ACP 回传的本机 resource_link 产物登记为目标聊天的 MaiBot 附件，返回 file_ref 摘要。"""
    uri = str(content.get("uri") or "").strip()
    if not uri:
        raise ValueError("ACP 产物缺少 uri")
    file_service = get_file_service()
    file_service.require_enabled()
    max_bytes = _effective_limit_bytes(file_service, cap=None)

    def read_local() -> tuple[bytes, str, str]:
        workspace = service.workspace.resolve()
        resolved = _file_uri_to_path(uri).resolve()
        if not resolved.is_relative_to(workspace):
            raise ValueError("ACP 产物文件不在当前 Agent 工作目录内")
        if not resolved.is_file():
            raise ValueError(f"找不到 ACP 产物文件：{resolved.name}")
        size = resolved.stat().st_size
        if size <= 0:
            raise ValueError(f"ACP 产物文件为空：{resolved.name}")
        if size > max_bytes:
            raise ValueError(f"ACP 产物文件超过 {max_bytes // (1024 * 1024)} MiB 大小限制")
        raw = resolved.read_bytes()
        name = sanitize_filename(str(content.get("name") or resolved.name), fallback=resolved.name)
        mime = (
            str(content.get("mimeType") or content.get("mime_type") or "").split(";", 1)[0].strip().lower()
            or mimetypes.guess_type(name)[0]
            or "application/octet-stream"
        )
        return raw, name, mime

    data, filename, mime_type = await asyncio.to_thread(read_local)
    asset = await file_service.create(target, filename, data, mime_type)
    return {
        "file_ref": asset.file_ref,
        "name": asset.name,
        "mime_type": asset.mime_type,
        "size": asset.size,
    }
