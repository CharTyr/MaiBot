"""ACP 工具权限审批策略引擎：工作区路径 containment 校验、按会话授权与选项匹配。"""

from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Sequence, Set, Tuple, Union

import os
import re

PermissionPolicyMode = Literal["always_allow", "allow_once", "ask", "read_only", "deny"]
PermissionDisposition = Literal["allow", "ask", "deny"]
PermissionDecision = Literal["allow_once", "allow_always", "reject_once", "reject_always"]
ChangedPaths = Union[List[str], Literal["unknown"]]

READ_TOOL_KINDS = frozenset({"read", "search", "think"})
MUTATION_TOOL_KINDS = frozenset({"edit", "delete", "move"})
RAW_INPUT_PATH_KEYS = ("path", "filePath", "file_path")
_WRITE_OR_EXEC_RAW_INPUT_KEYS = frozenset(
    {
        "command",
        "cmd",
        "script",
        "shell",
        "new_text",
        "newText",
        "new_string",
        "newString",
        "content",
        "contents",
        "diff",
        "patch",
        "edits",
        "writes",
        "old_path",
        "oldPath",
        "destination",
        "dest",
        "target_path",
        "targetPath",
    }
)
MAX_CHANGED_PATHS = 256

_URL_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def _checkable_path(value: Any) -> Optional[str]:
    """校验路径是否可按宿主语义解析；空白、NUL、波浪号、URL Scheme 或 POSIX 反斜杠视为不可校验。"""
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        return None
    if os.path.isabs(value):
        return value
    if value.startswith("~") or _URL_SCHEME_RE.match(value):
        return None
    if os.sep == "/" and "\\" in value:
        return None
    return value


def extract_changed_paths(tool_call: Dict[str, Any]) -> ChangedPaths:
    """提取一次工具调用涉及的全部文件路径；若包含未知操作或不可解析路径则返回 'unknown'。"""
    paths: List[str] = []
    seen: Set[str] = set()
    complete = True

    def require_path(candidate: Any) -> None:
        nonlocal complete
        checked = _checkable_path(candidate)
        if checked is None:
            complete = False
            return
        if checked not in seen:
            seen.add(checked)
            paths.append(checked)

    locations = tool_call.get("locations")
    if isinstance(locations, list):
        for loc in locations:
            if isinstance(loc, dict):
                require_path(loc.get("path"))
            else:
                complete = False
    elif locations is not None:
        complete = False

    content = tool_call.get("content")
    if isinstance(content, list):
        for entry in content:
            if not isinstance(entry, dict):
                complete = False
                continue
            entry_type = entry.get("type")
            if entry_type in {"content", "terminal"}:
                continue
            if entry_type != "diff":
                complete = False
                continue
            changes = entry.get("changes")
            if changes is None:
                require_path(entry.get("path"))
                continue
            if not isinstance(changes, list):
                complete = False
                continue
            if entry.get("path") is not None:
                require_path(entry.get("path"))
            for change in changes:
                if not isinstance(change, dict):
                    complete = False
                    continue
                operation = change.get("operation")
                if operation == "move":
                    require_path(change.get("oldPath"))
                    require_path(change.get("path"))
                elif operation in {"add", "delete", "modify", "copy"}:
                    require_path(change.get("path"))
                else:
                    complete = False
    elif content is not None:
        complete = False

    raw_input = tool_call.get("rawInput")
    if isinstance(raw_input, dict):
        for key in RAW_INPUT_PATH_KEYS:
            value = raw_input.get(key)
            if value is not None:
                require_path(value)

    if not complete or len(paths) > MAX_CHANGED_PATHS:
        return "unknown"
    return paths


def merge_changed_paths(left: Optional[ChangedPaths], right: Optional[ChangedPaths]) -> ChangedPaths:
    """合并多次工具更新收集到的路径集合；任一侧为 'unknown' 则保持 'unknown'。"""
    if left == "unknown" or right == "unknown":
        return "unknown"
    merged: List[str] = []
    seen: Set[str] = set()
    for group in (left or [], right or []):
        for item in group:
            if item not in seen:
                seen.add(item)
                merged.append(item)
                if len(merged) > MAX_CHANGED_PATHS:
                    return "unknown"
    return merged


def _resolve_permission_path(raw_path: str, cwd: Optional[str]) -> Optional[str]:
    cleaned = raw_path.strip()
    if not cleaned:
        return None
    if os.path.isabs(cleaned):
        return cleaned
    if not cwd or not cwd.strip():
        return None
    return os.path.join(cwd, cleaned)


def canonical_path_for_containment(raw_path: str, cwd: Optional[str]) -> Optional[Path]:
    """按真实文件系统语义逐级解析符号链接与 '..'，防止 symlink + '..' 逃逸工作区。"""
    joined = _resolve_permission_path(raw_path, cwd)
    if joined is None:
        return None
    try:
        # 绝不能在 realpath 前先 normpath，否则 'link_outside/../secret' 会先被纯词法折叠为工作区内路径。
        resolved = os.path.realpath(joined)
    except OSError:
        return None
    if not resolved:
        return None
    return Path(resolved)


def is_within_workspace(
    changed_paths: ChangedPaths,
    cwd: Optional[str],
    extra_roots: Sequence[str] = (),
) -> bool:
    """判断全部变更路径是否严格位于工作目录或允许根目录之内；未知路径一律 fail-closed 返回 False。"""
    if changed_paths == "unknown" or not changed_paths:
        return False
    roots: List[Path] = []
    base_cwd = _resolve_permission_path(cwd, os.getcwd()) if cwd and cwd.strip() else None
    if base_cwd is not None:
        canonical_cwd = canonical_path_for_containment(base_cwd, None)
        if canonical_cwd is not None:
            roots.append(canonical_cwd)
    for root in extra_roots:
        if not isinstance(root, str) or not root.strip():
            continue
        canonical_root = canonical_path_for_containment(root, base_cwd)
        if canonical_root is not None:
            roots.append(canonical_root)
    if not roots:
        return False

    for changed in changed_paths:
        canonical = canonical_path_for_containment(changed, base_cwd)
        if canonical is None:
            return False
        if not any(canonical.is_relative_to(root) for root in roots):
            return False
    return True


def resolve_tool_kind(tool_call: Dict[str, Any], *, subject: Optional[Dict[str, Any]] = None) -> str:
    """统一提取 ACP 权限请求的工具类别。"""
    if isinstance(subject, dict) and subject.get("type") == "command":
        return "execute"
    raw_kind = tool_call.get("kind")
    if isinstance(raw_kind, str) and raw_kind.strip():
        return raw_kind.strip().lower()
    return "other"


def permission_grant_key(tool_call: Dict[str, Any], *, subject: Optional[Dict[str, Any]] = None) -> str:
    """构造按会话记忆 'allow_always' / 'reject_always' 的稳定授权键。"""
    kind = resolve_tool_kind(tool_call, subject=subject)
    raw_name = tool_call.get("name") or tool_call.get("title") or ""
    normalized_name = " ".join(str(raw_name).strip().lower().split())[:120]
    return f"{kind}:{normalized_name}" if normalized_name else kind


def has_write_or_exec_evidence(
    tool_call: Dict[str, Any],
    subject: Optional[Dict[str, Any]],
    effective_paths: ChangedPaths,
) -> bool:
    """检测看似 read/search 的请求是否暗含写文件、diff 或命令执行/终端证据。"""
    if isinstance(subject, dict) and subject.get("type") == "command":
        return True
    if effective_paths == "unknown":
        return True
    content = tool_call.get("content")
    if isinstance(content, list):
        for entry in content:
            if not isinstance(entry, dict):
                return True
            # ACP v1 中 content.type == 'terminal' 代表命令执行终端，必须视为执行证据，不能按纯只读放行。
            if entry.get("type") != "content":
                return True
    elif content is not None:
        return True
    raw_input = tool_call.get("rawInput")
    if isinstance(raw_input, dict):
        for key, value in raw_input.items():
            if key in _WRITE_OR_EXEC_RAW_INPUT_KEYS and value is not None:
                return True
    return False


def evaluate_permission_policy(
    policy: PermissionPolicyMode,
    tool_call: Dict[str, Any],
    *,
    subject: Optional[Dict[str, Any]] = None,
    changed_paths: Optional[ChangedPaths] = None,
    cwd: Optional[str] = None,
    extra_roots: Sequence[str] = (),
    remote_workspace: bool = False,
    has_prior_write_exec: bool = False,
) -> Tuple[PermissionDisposition, Optional[bool]]:
    """根据配置的权限策略与工作区边界决定放行、询问或拒绝。

    外部 Agent 的持久授权（allow_always / reject_always）由对端按其实际授权范围维护，
    客户端不再按工具名做宽泛缓存自动放行，避免单条命令授权扩大到同类工具的其他高危操作。
    返回 (disposition, within_workspace)，其中 within_workspace 仅在涉及文件路径时为布尔值，否则为 None。
    """
    kind = resolve_tool_kind(tool_call, subject=subject)
    effective_paths = changed_paths if changed_paths is not None else extract_changed_paths(tool_call)
    within_ws: Optional[bool] = None
    if effective_paths == "unknown" or (isinstance(effective_paths, list) and len(effective_paths) > 0):
        # 远程工作区无法通过本机文件系统验证符号链接与边界，一律按未知/未校验 fail-closed 处理。
        within_ws = False if remote_workspace else is_within_workspace(effective_paths, cwd, extra_roots)

    if policy == "deny":
        return "deny", within_ws
    if policy in {"always_allow", "allow_once"}:
        return "allow", within_ws

    if (
        kind in READ_TOOL_KINDS
        and not has_prior_write_exec
        and not has_write_or_exec_evidence(tool_call, subject, effective_paths)
    ):
        return "allow", within_ws

    if policy == "read_only":
        return "deny", within_ws

    # policy == "ask"：所有非纯只读操作均交由 WebUI 人工审批，持久授权范围交由外部 Agent 自行裁剪。
    return "ask", within_ws


def select_permission_option(
    options: Sequence[Dict[str, Any]],
    decision: PermissionDecision,
) -> Tuple[Dict[str, Any], Optional[str]]:
    """根据决策意图在 ACP options 中挑选最佳 optionId 并返回 (response, matched_kind)。

    单次决策（allow_once / reject_once）严格不提权为持久授权（allow_always / reject_always）；
    持久决策在缺少对应选项时允许安全降级为单次选项。
    """
    preference_order: Dict[PermissionDecision, Tuple[str, ...]] = {
        "allow_once": ("allow_once",),
        "allow_always": ("allow_always", "allow_once"),
        "reject_once": ("reject_once",),
        "reject_always": ("reject_always", "reject_once"),
    }
    preferred_kinds = preference_order[decision]
    for target_kind in preferred_kinds:
        for opt in options:
            if not isinstance(opt, dict):
                continue
            if opt.get("kind") == target_kind and isinstance(opt.get("optionId"), str) and opt["optionId"]:
                return {"outcome": {"outcome": "selected", "optionId": opt["optionId"]}}, target_kind
    return {"outcome": {"outcome": "cancelled"}}, None


def pick_permission_option(
    options: Sequence[Dict[str, Any]],
    decision: PermissionDecision,
) -> Dict[str, Any]:
    """根据决策意图在 ACP options 中挑选最佳 optionId；无匹配选项时按协议返回 cancelled。"""
    response, _matched = select_permission_option(options, decision)
    return response


def auto_allow_decision(policy: PermissionPolicyMode) -> PermissionDecision:
    """当策略自动放行时返回对应的 ACP 授权决策：always_allow 优先持久放行，其余策略默认单次放行。"""
    return "allow_always" if policy == "always_allow" else "allow_once"
