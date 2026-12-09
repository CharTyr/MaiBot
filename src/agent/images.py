"""Agent 双向附图：聊天图片、工作目录图片、base64 Data URI 与受控 HTTPS 图片。"""

from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urljoin, urlsplit

from PIL import Image

import asyncio
import base64
import binascii
import httpx
import ipaddress
import re
import socket
import time

from src.common.data_models.message_component_data_model import ImageComponent

if TYPE_CHECKING:
    from .service import AgentService

MAX_AGENT_IMAGE_BYTES = 10 * 1024 * 1024
MAX_AGENT_IMAGES_PER_CALL = 8
RELAY_IMAGE_TTL_SECONDS = 7 * 86400
_CLEANUP_INTERVAL_SECONDS = 3600.0
_last_relay_cleanup_at = 0.0
_DATA_IMAGE_RE = re.compile(r"^data:image/[a-z0-9.+-]+;base64,(.+)$", re.IGNORECASE | re.DOTALL)


def _prune_relay_images(folder: Path, *, now: float | None = None) -> int:
    global _last_relay_cleanup_at
    current = time.time() if now is None else now
    if now is None and current - _last_relay_cleanup_at < _CLEANUP_INTERVAL_SECONDS:
        return 0
    _last_relay_cleanup_at = current
    if not folder.is_dir():
        return 0
    removed = 0
    cutoff = current - RELAY_IMAGE_TTL_SECONDS
    for entry in folder.iterdir():
        try:
            if entry.is_file() and entry.stat().st_mtime < cutoff:
                entry.unlink(missing_ok=True)
                removed += 1
        except OSError:
            continue
    return removed


def _decode_data_uri(reference: str) -> bytes:
    match = _DATA_IMAGE_RE.match(reference.strip())
    if not match:
        raise ValueError("无效的 data:image base64 URI")
    compact = re.sub(r"\s+", "", match.group(1))
    if len(compact) > (MAX_AGENT_IMAGE_BYTES * 4 // 3) + 16:
        raise ValueError(f"附图超过 {MAX_AGENT_IMAGE_BYTES // (1024 * 1024)} MiB 大小限制")
    try:
        data = base64.b64decode(compact, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("附图 base64 数据无效") from exc
    if not data:
        raise ValueError("附图数据为空")
    if len(data) > MAX_AGENT_IMAGE_BYTES:
        raise ValueError(f"附图超过 {MAX_AGENT_IMAGE_BYTES // (1024 * 1024)} MiB 大小限制")
    return data


def _ensure_public_https_host(url: str) -> None:
    parsed = urlsplit(url)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ValueError("远程附图仅支持公开 https:// 链接")
    port = parsed.port or 443
    try:
        infos = socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError(f"无法解析附图域名：{parsed.hostname}") from exc
    if not infos:
        raise ValueError(f"无法解析附图域名：{parsed.hostname}")
    for info in infos:
        addr = ipaddress.ip_address(info[4][0].split("%", 1)[0])
        if (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_multicast
            or addr.is_reserved
            or addr.is_unspecified
        ):
            raise ValueError("拒绝访问非公网地址的附图链接")


async def _fetch_https_image(url: str) -> bytes:
    current = url.strip()
    async with httpx.AsyncClient(follow_redirects=False, timeout=15.0, trust_env=False) as client:
        for _ in range(4):
            await asyncio.to_thread(_ensure_public_https_host, current)
            async with client.stream("GET", current) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location", "").strip()
                    if not location:
                        raise ValueError("附图重定向缺少目标地址")
                    current = urljoin(current, location)
                    continue
                if response.status_code != 200:
                    raise ValueError(f"下载远程附图失败：HTTP {response.status_code}")
                buf = bytearray()
                async for chunk in response.aiter_bytes():
                    buf.extend(chunk)
                    if len(buf) > MAX_AGENT_IMAGE_BYTES:
                        raise ValueError(f"远程附图超过 {MAX_AGENT_IMAGE_BYTES // (1024 * 1024)} MiB 大小限制")
                if not buf:
                    raise ValueError("远程附图内容为空")
                return bytes(buf)
    raise ValueError("远程附图重定向次数过多")


def _classify_inbound_image_ref_sync(service: "AgentService", reference: str) -> Tuple[str, str]:
    from .files import classify_sandbox_ref_sync

    ref = reference.strip()
    lowered = ref.lower()
    if lowered.startswith("data:image/"):
        return "data", ref
    if lowered.startswith(("https://", "http://")):
        return "https", ref
    if re.fullmatch(r"[a-f0-9]{64}", ref):
        return "relay_hash", ref
    sandbox_norm = classify_sandbox_ref_sync(service, ref)
    if sandbox_norm is not None:
        return "sandbox", sandbox_norm
    return "workspace", ref


async def should_fetch_inbound_images_async(
    service: "AgentService",
    references: Sequence[str],
) -> bool:
    """判断 Agent 回传的图片列表中是否包含云端沙箱图片（需转后台防 MCP 客户端超时）。"""
    if isinstance(references, str) or not references:
        return False

    def _check() -> bool:
        for raw in references:
            if not isinstance(raw, str) or not raw.strip():
                continue
            kind, _ = _classify_inbound_image_ref_sync(service, raw)
            if kind == "sandbox":
                return True
        return False

    return await asyncio.to_thread(_check)


async def prevalidate_inbound_images(
    service: "AgentService",
    references: Sequence[str],
) -> None:
    """在 MCP 立即回执前对入站附图做同步快检（类型、数量、SSRF、沙箱路径与本地越界）。"""
    from .files import resolve_sandbox_fetcher_python, validate_sandbox_ref

    if isinstance(references, str) or not all(isinstance(ref, str) and ref.strip() for ref in references):
        raise ValueError("images 必须是非空图片引用组成的列表")
    if not references:
        return
    if len(references) > MAX_AGENT_IMAGES_PER_CALL:
        raise ValueError(f"单次最多回传 {MAX_AGENT_IMAGES_PER_CALL} 张图片")

    folder = service.workspace / "relay_images"

    def _validate_all() -> None:
        has_sandbox = False
        for raw_ref in references:
            kind, norm = _classify_inbound_image_ref_sync(service, raw_ref)
            if kind == "sandbox":
                validate_sandbox_ref(norm)
                has_sandbox = True
            elif kind == "https":
                _ensure_public_https_host(norm)
            elif kind == "data":
                if not _DATA_IMAGE_RE.match(norm):
                    raise ValueError("无效的 data:image base64 URI")
            elif kind == "relay_hash":
                matches = list(folder.glob(norm + ".*"))
                if len(matches) != 1:
                    raise ValueError(f"没有唯一的工作区图片：{norm}")
            else:
                path = service.image_path(norm)
                if not path.is_file():
                    raise FileNotFoundError(f"找不到附图文件：{norm}")
        if has_sandbox and resolve_sandbox_fetcher_python(service) is None:
            raise ValueError("未找到可用的 museai-acp Python 运行时，无法拉取 sandbox:// 图片")

    await asyncio.to_thread(_validate_all)


def _save_relay_image(folder: Path, data: bytes) -> Tuple[ImageComponent, Dict[str, str]]:
    if not data:
        raise ValueError("附图数据为空")
    if len(data) > MAX_AGENT_IMAGE_BYTES:
        raise ValueError(f"附图超过 {MAX_AGENT_IMAGE_BYTES // (1024 * 1024)} MiB 大小限制")
    with Image.open(BytesIO(data)) as decoded:
        image_format = decoded.format
        if not isinstance(image_format, str) or not image_format:
            raise ValueError("无法识别附图格式")
        suffix = image_format.lower()
    folder.mkdir(parents=True, exist_ok=True)
    image = ImageComponent(binary_hash="", binary_data=data)
    path = folder / f"{image.binary_hash}.{suffix}"
    path.write_bytes(data)
    image.content = f"[传话图片 hash={image.binary_hash}，附件文件={path}]"
    return image, {"hash": image.binary_hash, "path": str(path)}


async def resolve_images_partial(
    service: "AgentService",
    caller: str,
    references: Sequence[str],
    *,
    prefetched_sandbox: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[List[ImageComponent], List[Dict[str, str]], List[Dict[str, str]]]:
    """容错解析入站附图（支持 sandbox:// 批量复用），单张失败不连累其余图片。"""
    from .files import fetch_sandbox_files_batch

    if isinstance(references, str) or not all(isinstance(ref, str) and ref.strip() for ref in references):
        raise ValueError("images 必须是非空图片引用组成的列表")
    if not references:
        return [], [], []
    if caller != service.agent_id:
        media, attachments = await resolve_images(service, caller, references)
        return media, attachments, []
    if len(references) > MAX_AGENT_IMAGES_PER_CALL:
        raise ValueError(f"单次最多回传 {MAX_AGENT_IMAGES_PER_CALL} 张图片")

    workspace = service.workspace
    folder = workspace / "relay_images"
    await asyncio.to_thread(_prune_relay_images, folder)

    classified: List[Tuple[int, str, str, str]] = await asyncio.to_thread(
        lambda: [
            (idx, raw_ref, *_classify_inbound_image_ref_sync(service, raw_ref))
            for idx, raw_ref in enumerate(references)
        ]
    )
    sandbox_entries = [(idx, raw_ref, norm) for idx, raw_ref, kind, norm in classified if kind == "sandbox"]
    sandbox_results: Dict[int, Dict[str, Any]] = {}
    missing_sandbox: List[Tuple[int, str, str]] = []
    for entry in sandbox_entries:
        idx, _raw_ref, norm = entry
        if prefetched_sandbox is not None and norm in prefetched_sandbox:
            sandbox_results[idx] = prefetched_sandbox[norm]
        else:
            missing_sandbox.append(entry)
    if missing_sandbox:
        try:
            batch_out = await fetch_sandbox_files_batch(
                service,
                [norm for _, _, norm in missing_sandbox],
                MAX_AGENT_IMAGE_BYTES,
            )
            for (idx, _, _), item in zip(missing_sandbox, batch_out, strict=True):
                sandbox_results[idx] = item
        except Exception as exc:  # noqa: BLE001
            for idx, _, _ in missing_sandbox:
                sandbox_results[idx] = {"ok": False, "error": str(exc)}

    images: List[ImageComponent] = []
    attachments: List[Dict[str, str]] = []
    failed: List[Dict[str, str]] = []
    for idx, raw_ref, kind, norm in classified:
        try:
            if kind == "sandbox":
                item = sandbox_results.get(idx) or {"ok": False, "error": "云端沙箱拉取结果缺失"}
                if not item.get("ok"):
                    raise RuntimeError(str(item.get("error") or "云端沙箱图片拉取失败"))
                data = item["data"]
            elif kind == "data":
                data = await asyncio.to_thread(_decode_data_uri, norm)
            elif kind == "https":
                data = await _fetch_https_image(norm)
            elif kind == "relay_hash":
                matches = await asyncio.to_thread(lambda ref=norm: list(folder.glob(ref + ".*")))
                if len(matches) != 1:
                    raise ValueError(f"没有唯一的工作区图片：{norm}")
                data = await asyncio.to_thread(matches[0].read_bytes)
            else:
                path = await asyncio.to_thread(service.image_path, norm)
                if not await asyncio.to_thread(path.is_file):
                    raise FileNotFoundError(f"找不到附图文件：{norm}")
                data = await asyncio.to_thread(path.read_bytes)
            image, attachment = await asyncio.to_thread(_save_relay_image, folder, data)
            images.append(image)
            attachments.append(attachment)
        except Exception as exc:  # noqa: BLE001
            failed.append({"ref": raw_ref, "error": str(exc)})
    return images, attachments, failed


async def resolve_images(
    service: "AgentService", caller: str, references: Sequence[str]
) -> Tuple[List[ImageComponent], List[Dict[str, str]]]:
    if isinstance(references, str) or not all(isinstance(ref, str) and ref.strip() for ref in references):
        raise ValueError("images 必须是非空图片引用组成的列表")
    images: List[ImageComponent] = []
    attachments: List[Dict[str, str]] = []
    if not references:
        return images, attachments
    if caller == service.agent_id and len(references) > MAX_AGENT_IMAGES_PER_CALL:
        raise ValueError(f"单次最多回传 {MAX_AGENT_IMAGES_PER_CALL} 张图片")
    from .files import fetch_sandbox_file
    from .messaging import source_images

    available = await source_images(caller) if caller != service.agent_id else {}
    workspace = service.workspace
    folder = workspace / "relay_images"
    await asyncio.to_thread(_prune_relay_images, folder)

    for reference in references:
        if reference in available:
            for original in available[reference]:
                image = original.clone()
                await image.load_image_binary()
                image, attachment = await asyncio.to_thread(_save_relay_image, folder, image.binary_data)
                images.append(image)
                attachments.append(attachment)
            continue
        if caller != service.agent_id:
            raise ValueError(f"当前聊天上下文中没有图片：{reference}；请使用带图消息 ID 或图片 hash")

        kind, norm = await asyncio.to_thread(_classify_inbound_image_ref_sync, service, reference)
        if kind == "data":
            data = await asyncio.to_thread(_decode_data_uri, norm)
        elif kind == "https":
            data = await _fetch_https_image(norm)
        elif kind == "sandbox":
            data, _filename, _mime_type = await fetch_sandbox_file(service, norm, MAX_AGENT_IMAGE_BYTES)
        elif kind == "relay_hash":
            matches = await asyncio.to_thread(lambda ref=norm: list(folder.glob(ref + ".*")))
            if len(matches) != 1:
                raise ValueError(f"没有唯一的工作区图片：{norm}")
            data = await asyncio.to_thread(matches[0].read_bytes)
        else:
            path = await asyncio.to_thread(service.image_path, norm)
            if not await asyncio.to_thread(path.is_file):
                raise FileNotFoundError(f"找不到附图文件：{reference}")
            data = await asyncio.to_thread(path.read_bytes)
        image, attachment = await asyncio.to_thread(_save_relay_image, folder, data)
        images.append(image)
        attachments.append(attachment)
    return images, attachments
