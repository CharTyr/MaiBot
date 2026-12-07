"""Agent 双向附图：聊天图片、工作目录图片、base64 Data URI 与受控 HTTPS 图片。"""

from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Dict, List, Sequence, Tuple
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


async def resolve_images(
    service: "AgentService", caller: str, references: Sequence[str],
) -> Tuple[List[ImageComponent], List[Dict[str, str]]]:
    if isinstance(references, str) or not all(isinstance(ref, str) and ref for ref in references):
        raise ValueError("images 必须是非空图片引用组成的列表")
    images: List[ImageComponent] = []
    attachments: List[Dict[str, str]] = []
    if not references:
        return images, attachments

    from .messaging import source_images

    available = await source_images(caller) if caller != service.agent_id else {}
    workspace = service.workspace
    folder = workspace / "relay_images"
    await asyncio.to_thread(_prune_relay_images, folder)

    def save(data: bytes) -> Tuple[ImageComponent, Dict[str, str]]:
        # 校验真实图片格式，原始字节保真保存；阻塞解码和文件操作在线程池进行。
        if len(data) > MAX_AGENT_IMAGE_BYTES:
            raise ValueError(f"附图超过 {MAX_AGENT_IMAGE_BYTES // (1024 * 1024)} MiB 大小限制")
        with Image.open(BytesIO(data)) as decoded:
            image_format = decoded.format
            if not isinstance(image_format, str) or not image_format:
                raise ValueError("无法识别图片格式")
            suffix = image_format.lower()
            decoded.verify()
        image = ImageComponent(binary_hash="", binary_data=data)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{image.binary_hash}.{suffix}"
        path.write_bytes(data)
        image.content = f"[传话图片 hash={image.binary_hash}，附件文件={path}]"
        return image, {"hash": image.binary_hash, "path": str(path)}

    for reference in references:
        if reference in available:
            for original in available[reference]:
                image = original.clone()
                await image.load_image_binary()
                image, attachment = await asyncio.to_thread(save, image.binary_data)
                images.append(image)
                attachments.append(attachment)
            continue
        elif caller == service.agent_id and reference.lstrip().lower().startswith("data:image/"):
            data = await asyncio.to_thread(_decode_data_uri, reference)
        elif caller == service.agent_id and reference.lstrip().lower().startswith(("https://", "http://")):
            data = await _fetch_https_image(reference)
        elif caller == service.agent_id and re.fullmatch(r"[a-f0-9]{64}", reference):
            matches = await asyncio.to_thread(lambda reference=reference: list(folder.glob(reference + ".*")))
            if len(matches) != 1:
                raise ValueError(f"没有唯一的工作区图片：{reference}")
            data = await asyncio.to_thread(matches[0].read_bytes)
        elif caller == service.agent_id:
            path = await asyncio.to_thread(service.image_path, reference)
            data = await asyncio.to_thread(path.read_bytes)
        else:
            raise ValueError(f"当前聊天上下文中没有图片：{reference}；请使用带图消息 ID 或图片 hash")
        image, attachment = await asyncio.to_thread(save, data)
        images.append(image)
        attachments.append(attachment)
    return images, attachments
