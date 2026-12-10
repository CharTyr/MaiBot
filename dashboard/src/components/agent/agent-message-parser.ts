import { type AgentEvent, type AgentSessionSummary } from '@/lib/agent-api'

export interface ParsedAttachmentMeta {
  name?: string
  ref?: string
  file_ref?: string
  mime_type?: string
  size?: number
}

export interface ParsedRelayEnvelope {
  isRelay: boolean
  relayId?: string
  sourceName?: string
  replyTarget?: string
  body: string
  images: ParsedAttachmentMeta[]
  files: ParsedAttachmentMeta[]
  raw: string
}

const RELAY_HEADER_RE =
  /^\[传话\s+([^\s，,\]]+)[，,]\s*来自\s+(.+?)[，,]\s*回复目标\s+([^\]]+)\]\r?\n?/

const RELAY_FOOTER_PREFIXES = [
  '这是传话内容，可通过 ',
  '注意：回复器看不到本条传话正文',
]

const ATTACHMENT_LINE_PATTERNS: Array<{
  kind: 'images' | 'files'
  prefixRe: RegExp
}> = [
  { kind: 'images', prefixRe: /^附图：(\[.*\])$/ },
  { kind: 'files', prefixRe: /^附件文件(?:（[^）]*）)?：(\[.*\])$/ },
]

export function itemText(item: AgentEvent['items'][number]): string {
  return [
    ...(item.summary_parts ?? []),
    ...(item.text_parts ?? []),
    ...(item.parts ?? []).filter((part) => part.type === 'text').map((part) => part.text),
  ]
    .filter(Boolean)
    .join('\n')
}

function parseMetaList(jsonStr: string): ParsedAttachmentMeta[] {
  try {
    const parsed: unknown = JSON.parse(jsonStr)
    if (!Array.isArray(parsed)) return []
    return parsed
      .filter((entry): entry is Record<string, unknown> => Boolean(entry && typeof entry === 'object'))
      .map((entry) => ({
        name: typeof entry.name === 'string' ? entry.name : undefined,
        ref: typeof entry.ref === 'string' ? entry.ref : undefined,
        file_ref: typeof entry.file_ref === 'string' ? entry.file_ref : undefined,
        mime_type: typeof entry.mime_type === 'string' ? entry.mime_type : undefined,
        size: typeof entry.size === 'number' ? entry.size : undefined,
      }))
  } catch {
    return []
  }
}

export function parseRelayEnvelope(rawText: string): ParsedRelayEnvelope {
  const match = RELAY_HEADER_RE.exec(rawText)
  if (!match) {
    return {
      isRelay: false,
      body: rawText,
      images: [],
      files: [],
      raw: rawText,
    }
  }

  const [, relayId, sourceName, replyTarget] = match
  const rest = rawText.slice(match[0].length)
  const lines = rest.split(/\r?\n/)

  const images: ParsedAttachmentMeta[] = []
  const files: ParsedAttachmentMeta[] = []

  // Strip known trailing boilerplate & structured attachment JSON lines from the bottom up.
  let end = lines.length
  while (end > 0) {
    const line = lines[end - 1].trim()
    if (!line) {
      end -= 1
      continue
    }
    if (RELAY_FOOTER_PREFIXES.some((prefix) => line.startsWith(prefix))) {
      end -= 1
      continue
    }
    if (line.startsWith('以下附件拉取失败')) {
      end -= 1
      continue
    }
    let matchedAttachment = false
    for (const pattern of ATTACHMENT_LINE_PATTERNS) {
      const attMatch = pattern.prefixRe.exec(line)
      if (attMatch) {
        const parsed = parseMetaList(attMatch[1])
        if (pattern.kind === 'images') images.unshift(...parsed)
        else files.unshift(...parsed)
        matchedAttachment = true
        end -= 1
        break
      }
    }
    if (!matchedAttachment) break
  }

  const body = lines.slice(0, end).join('\n').trim()
  return {
    isRelay: true,
    relayId: relayId.trim(),
    sourceName: sourceName.trim(),
    replyTarget: replyTarget.trim(),
    body,
    images,
    files,
    raw: rawText,
  }
}

interface ScopeHint {
  scopeKey: string
  chatId?: string
  chatName?: string
}

/**
 * 兜底推断旧版 rollout 记录的归属会话（即便后端尚未重启执行启动期回填，前端也能按 external_session_id 与时序准确还原）。
 */
export function inferMissingEventScopes(
  events: AgentEvent[],
  sessions: AgentSessionSummary[],
  sessionScope: 'per_chat' | 'shared',
  sharedScopeKey = '__shared__',
  directScopeKey = '__direct__'
): AgentEvent[] {
  const scopeMeta = new Map<string, { chatId?: string; chatName?: string }>()
  const turnScope = new Map<string, ScopeHint>()

  for (const session of sessions) {
    scopeMeta.set(session.scope_key, {
      chatId: session.chat_id || undefined,
      chatName: session.chat_name || undefined,
    })
    if (session.external_session_id) {
      turnScope.set(session.external_session_id, {
        scopeKey: session.scope_key,
        chatId: session.chat_id || undefined,
        chatName: session.chat_name || undefined,
      })
    }
  }

  for (const event of events) {
    if (!event.scope_key) continue
    const ltid = event.items[0]?.logical_turn_id
    if (ltid && !turnScope.has(ltid)) {
      turnScope.set(ltid, {
        scopeKey: event.scope_key,
        chatId: event.chat_id,
        chatName: event.chat_name,
      })
    }
  }

  let lastUserScope: ScopeHint | null = null

  return events.map((event) => {
    const firstItem = event.items[0]
    const ltid = firstItem?.logical_turn_id

    if (event.kind === 'user') {
      const rawText = firstItem ? itemText(firstItem) : ''
      const parsed = rawText ? parseRelayEnvelope(rawText) : null
      const chatId = event.chat_id || parsed?.replyTarget || undefined
      const resolvedScope =
        event.scope_key ||
        (sessionScope === 'shared' ? sharedScopeKey : chatId || directScopeKey)
      const meta = scopeMeta.get(resolvedScope)
      const chatName = event.chat_name || meta?.chatName || parsed?.sourceName || undefined
      lastUserScope = { scopeKey: resolvedScope, chatId, chatName }

      if (event.scope_key && (event.chat_id || !chatId) && (event.chat_name || !chatName)) {
        return event
      }
      return {
        ...event,
        scope_key: resolvedScope,
        ...(chatId ? { chat_id: chatId } : {}),
        ...(chatName ? { chat_name: chatName } : {}),
      }
    }

    if (event.scope_key) {
      if (ltid) {
        turnScope.set(ltid, {
          scopeKey: event.scope_key,
          chatId: event.chat_id,
          chatName: event.chat_name,
        })
      }
      return event
    }

    let mapped: ScopeHint | undefined = ltid ? turnScope.get(ltid) : undefined
    if (!mapped && event.chat_id) {
      const sk = sessionScope === 'shared' ? sharedScopeKey : event.chat_id
      mapped = {
        scopeKey: sk,
        chatId: event.chat_id,
        chatName: event.chat_name || scopeMeta.get(sk)?.chatName,
      }
    }
    if (!mapped && lastUserScope) {
      mapped = lastUserScope
    }
    if (!mapped) return event

    if (ltid) {
      turnScope.set(ltid, mapped)
    }
    return {
      ...event,
      scope_key: mapped.scopeKey,
      ...(event.chat_id || mapped.chatId ? { chat_id: event.chat_id || mapped.chatId } : {}),
      ...(event.chat_name || mapped.chatName
        ? { chat_name: event.chat_name || mapped.chatName }
        : {}),
    }
  })
}

export function extractEventPreview(event: AgentEvent): string {
  for (const item of event.items) {
    if (item.display_kind === 'plan' && item.plan_entries?.length) {
      const active =
        item.plan_entries.find((entry) => entry.status === 'in_progress') ?? item.plan_entries[0]
      return active.content.trim().slice(0, 90)
    }
    if (item.tool_call?.func_name) {
      return `⌘ ${item.tool_call.func_name}`
    }
    const raw = itemText(item).trim()
    if (!raw) continue
    const clean =
      event.kind === 'user' ? parseRelayEnvelope(raw).body || raw : raw
    const firstLine = clean
      .split(/\r?\n/)
      .map((line) => line.replace(/^#+\s*/, '').replace(/[*_`]/g, '').trim())
      .find(Boolean)
    if (firstLine) {
      return firstLine.length > 90 ? `${firstLine.slice(0, 88)}…` : firstLine
    }
  }
  return ''
}

export function formatCompactTime(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  const now = new Date()
  const sameDay =
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate()
  const hh = String(date.getHours()).padStart(2, '0')
  const mm = String(date.getMinutes()).padStart(2, '0')
  if (sameDay) return `${hh}:${mm}`
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  return `${month}/${day} ${hh}:${mm}`
}
