"""外接 Agent 的完整执行记录；图片单独保存。"""

from copy import deepcopy
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple
from uuid import uuid4

import asyncio
import base64
import hashlib
import json
import os
import threading

from src.common.async_work import run_sync_work
from src.llm_models.payload_content.context_item import ContextItem
from src.llm_models.payload_content.context_snapshot import (
    deserialize_context_item_snapshot,
    serialize_context_item_snapshot,
)


class AgentHistory:
    MAX_IN_MEMORY_RECORDS = 1000
    STREAM_FLUSH_DELAY = 0.5

    def __init__(self, root: Path) -> None:
        self.root = root
        self.records: List[Dict[str, Any]] = []
        self._record_ids: Set[str] = set()
        self._base_index: int = 0
        self._generation: str = uuid4().hex
        self._state_lock = threading.Lock()
        self._write_lock = asyncio.Lock()
        self._pending: Optional[Tuple[str, Dict[str, Any]]] = None
        self._flush_task: Optional[asyncio.Task[None]] = None

    @property
    def generation(self) -> str:
        with self._state_lock:
            return self._generation

    @property
    def base_index(self) -> int:
        with self._state_lock:
            return self._base_index

    @property
    def next_index(self) -> int:
        with self._state_lock:
            return self._base_index + len(self.records)

    def load(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / "rollout.jsonl"
        lines = self._tail_lines(path, self.MAX_IN_MEMORY_RECORDS) if path.exists() else []
        loaded = [json.loads(line) for line in lines]
        with self._state_lock:
            self.records = loaded
            self._record_ids = {record["id"] for record in loaded}
            self._base_index = 0
            self._generation = uuid4().hex

    @staticmethod
    def _extract_logical_turn_id(record: Dict[str, Any]) -> str:
        for item in record.get("items") or ():
            if not isinstance(item, dict):
                continue
            meta = item.get("meta")
            if isinstance(meta, dict):
                ltid = meta.get("logical_turn_id")
                if isinstance(ltid, str) and ltid:
                    return ltid
            ltid_direct = item.get("logical_turn_id")
            if isinstance(ltid_direct, str) and ltid_direct:
                return ltid_direct
        return ""

    def backfill_scopes(
        self,
        *,
        scope_resolver: Callable[[str], str],
        session_to_scope: Optional[Dict[str, str]] = None,
    ) -> int:
        """为历史 rollout 中缺失 scope_key/chat_id 的旧记录做内存态归属回填，避免按会话查看时遗漏 Agent 回复。"""
        special_scopes = {"__shared__", "__direct__"}
        updated = 0
        with self._state_lock:
            turn_scope: Dict[str, Tuple[str, str]] = {}
            if session_to_scope:
                for ext_sid, sk in session_to_scope.items():
                    if isinstance(ext_sid, str) and ext_sid and isinstance(sk, str) and sk:
                        cid = "" if sk in special_scopes else sk
                        turn_scope[ext_sid] = (sk, cid)

            for rec in self.records:
                sk = str(rec.get("scope_key") or "").strip()
                if not sk:
                    continue
                cid = str(rec.get("chat_id") or rec.get("reply_to") or "").strip()
                ltid = self._extract_logical_turn_id(rec)
                if ltid and ltid not in turn_scope:
                    turn_scope[ltid] = (sk, cid)

            last_user_scope: Optional[Tuple[str, str]] = None
            for rec in self.records:
                sk = str(rec.get("scope_key") or "").strip()
                cid = str(rec.get("chat_id") or rec.get("reply_to") or "").strip()
                if rec.get("kind") == "user":
                    if not sk:
                        resolved = scope_resolver(cid)
                        if resolved:
                            rec["scope_key"] = resolved
                            sk = resolved
                            updated += 1
                    if cid and not rec.get("chat_id"):
                        rec["chat_id"] = cid
                    if sk:
                        last_user_scope = (sk, cid)
                    continue

                ltid = self._extract_logical_turn_id(rec)
                if sk:
                    if cid and not rec.get("chat_id"):
                        rec["chat_id"] = cid
                    if ltid:
                        turn_scope[ltid] = (sk, cid)
                    continue

                mapped = turn_scope.get(ltid) if ltid else None
                if mapped is None and cid:
                    mapped = (scope_resolver(cid), cid)
                if mapped is None and last_user_scope is not None:
                    mapped = last_user_scope
                if mapped is not None and mapped[0]:
                    rec_sk, rec_cid = mapped
                    rec["scope_key"] = rec_sk
                    if rec_cid and not rec.get("chat_id"):
                        rec["chat_id"] = rec_cid
                    if ltid:
                        turn_scope[ltid] = (rec_sk, rec_cid)
                    updated += 1
        return updated

    @staticmethod
    def _tail_lines(path: Path, limit: int) -> List[str]:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            position = handle.tell()
            if position == 0:
                return []
            chunks: List[bytes] = []
            newlines = 0
            while position > 0 and newlines <= limit:
                step = min(65536, position)
                position -= step
                handle.seek(position)
                chunk = handle.read(step)
                chunks.append(chunk)
                newlines += chunk.count(b"\n")
            data = b"".join(reversed(chunks))
        if position > 0:
            data = data.split(b"\n", 1)[1]
        lines = [line.decode("utf-8") for line in data.splitlines() if line]
        return lines[-limit:]

    def pack(self, items: Sequence[ContextItem]) -> List[Dict[str, Any]]:
        snapshots = [serialize_context_item_snapshot(item) for item in items]
        for raw in snapshots:
            for part in raw.get("parts", []):
                if part["type"] == "image":
                    data = base64.b64decode(part.pop("image_base64"), validate=True)
                    filename = hashlib.sha256(data).hexdigest() + "." + part["image_format"]
                    folder = self.root / "images"
                    folder.mkdir(parents=True, exist_ok=True)
                    (folder / filename).write_bytes(data)
                    part["image_file"] = filename
        return snapshots

    def unpack(self, snapshots: Sequence[Dict[str, Any]]) -> List[ContextItem]:
        restored = deepcopy(snapshots)
        for raw in restored:
            for part in raw.get("parts", []):
                if part["type"] == "image":
                    filename = part.pop("image_file")
                    part["image_base64"] = base64.b64encode((self.root / "images" / filename).read_bytes()).decode()
        return [deserialize_context_item_snapshot(raw) for raw in restored]

    async def append(self, record: Dict[str, Any], *, stream_key: Optional[str] = None) -> None:
        # ACP 通知与输入消费可能同时提交；取消必须等落盘完成后才释放提交锁。
        async with self._write_lock:
            if stream_key is None or (self._pending is not None and self._pending[0] != stream_key):
                await self._flush_pending_locked()
            if stream_key is None:
                await run_sync_work(self._append, record)
                return
            self._buffer_stream(stream_key, record)
            self._ensure_flush_task()

    async def flush(self) -> None:
        task = self._flush_task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            self._flush_task = None
        async with self._write_lock:
            await self._flush_pending_locked()

    def _ensure_flush_task(self) -> None:
        if self._flush_task is not None and not self._flush_task.done():
            return
        self._flush_task = asyncio.create_task(self._flush_after_delay(), name="agent.history.flush")

    async def _flush_after_delay(self) -> None:
        try:
            await asyncio.sleep(self.STREAM_FLUSH_DELAY)
        except asyncio.CancelledError:
            raise
        async with self._write_lock:
            await self._flush_pending_locked()

    async def _flush_pending_locked(self) -> None:
        if self._pending is None:
            return
        _key, record = self._pending
        self._pending = None
        await run_sync_work(self._append, record)

    def _buffer_stream(self, stream_key: str, record: Dict[str, Any]) -> None:
        if self._pending is None:
            self._pending = (stream_key, record)
            return
        self._merge_record(self._pending[1], record)

    @staticmethod
    def _merge_record(target: Dict[str, Any], incoming: Dict[str, Any]) -> None:
        left_items = target.get("items") or []
        right_items = incoming.get("items") or []
        if len(left_items) != 1 or len(right_items) != 1:
            left_items.extend(right_items)
            target["items"] = left_items
            return
        left, right = left_items[0], right_items[0]
        if left.get("item_type") != right.get("item_type") or left.get("display_kind") or right.get("display_kind"):
            left_items.append(right)
            return
        left_text = left.get("text_parts")
        right_text = right.get("text_parts")
        if isinstance(left_text, list) and isinstance(right_text, list) and len(left_text) == len(right_text) == 1:
            left_text[0] += right_text[0]
            return
        left_parts = left.get("parts")
        right_parts = right.get("parts")
        if (
            isinstance(left_parts, list)
            and isinstance(right_parts, list)
            and len(left_parts) == len(right_parts) == 1
            and left_parts[0].get("type") == "text"
            and right_parts[0].get("type") == "text"
        ):
            left_parts[0]["text"] += right_parts[0]["text"]
            return
        left_items.append(right)

    def _append(self, record: Dict[str, Any]) -> None:
        # pending 写入与 rollout 提交之间即使进程中断，也不会重复提交同一回合。
        with self._state_lock:
            if record["id"] in self._record_ids:
                return
        with (self.root / "rollout.jsonl").open("a", encoding="utf-8") as output:
            output.write(json.dumps(record, ensure_ascii=False) + "\n")
            output.flush()
        with self._state_lock:
            if record["id"] in self._record_ids:
                return
            self.records.append(record)
            self._record_ids.add(record["id"])
            overflow = len(self.records) - self.MAX_IN_MEMORY_RECORDS
            if overflow > 0:
                dropped = self.records[:overflow]
                del self.records[:overflow]
                self._base_index += overflow
                for old in dropped:
                    self._record_ids.discard(old["id"])

    @staticmethod
    def _format_records(records: Sequence[Dict[str, Any]], start_index: int) -> List[Dict[str, Any]]:
        output: List[Dict[str, Any]] = []
        for idx, record in enumerate(records, start=start_index):
            event: Dict[str, Any] = {
                "index": idx,
                "id": record["id"],
                "time": record["time"],
                "kind": record["kind"],
                "items": [
                    {
                        **{key: value for key, value in item.items() if key != "meta"},
                        "logical_turn_id": item["meta"]["logical_turn_id"],
                    }
                    for item in record["items"]
                ],
            }
            if "scope_key" in record:
                event["scope_key"] = record["scope_key"]
            chat_id = record.get("chat_id") or record.get("reply_to")
            if isinstance(chat_id, str) and chat_id:
                event["chat_id"] = chat_id
            output.append(event)
        return output

    def snapshot_events(
        self,
        after: int = 0,
        *,
        client_generation: str = "",
    ) -> Tuple[List[Dict[str, Any]], int, int, bool, str]:
        """在同一锁快照下原子返回增量事件、边界游标与代次，避免并发追加或重载导致漏事件。"""
        with self._state_lock:
            base_idx = self._base_index
            next_idx = base_idx + len(self.records)
            gen = self._generation
            generation_mismatch = bool(client_generation and client_generation != gen)
            history_reset = generation_mismatch or after > next_idx or (after > 0 and after < base_idx)
            effective_after = 0 if history_reset else after
            start_offset = max(0, effective_after - base_idx)
            sliced = list(self.records[start_offset:])
            start_index = base_idx + start_offset
        return self._format_records(sliced, start_index), base_idx, next_idx, history_reset, gen

    def events(self, after: int = 0) -> List[Dict[str, Any]]:
        with self._state_lock:
            base_idx = self._base_index
            start_offset = max(0, after - base_idx)
            sliced = list(self.records[start_offset:])
            start_index = base_idx + start_offset
        return self._format_records(sliced, start_index)
