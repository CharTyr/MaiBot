import {
  ArrowDown,
  BrainCircuit,
  Check,
  ChevronRight,
  Circle,
  CircleAlert,
  Code2,
  Copy,
  CornerUpRight,
  FileText,
  Image as ImageIcon,
  ListChecks,
  Loader2,
  Lock,
  MessageSquare,
  PanelLeft,
  Pause,
  PenLine,
  Play,
  RotateCcw,
  Search,
  Send,
  ShieldOff,
  Square,
  Wrench,
  X,
} from 'lucide-react'
import {
  type FormEvent,
  type KeyboardEvent,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import { useTranslation } from 'react-i18next'

import { MarkdownRenderer } from '@/components/markdown-renderer'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  ConversationAvatar,
  ConversationHeader,
  MessageComposerFrame,
} from '@/components/ui/conversation'
import { Input } from '@/components/ui/input'
import { StatusLight, type LightStatus } from '@/components/ui/status-light'
import { PageFrame } from '@/components/ui/surface'
import {
  type AgentApi,
  type AgentEvent,
  type AgentPendingPermission,
  type AgentPermissionDecision,
  type AgentPermissionPolicy,
  type AgentPlanEntry,
  type AgentSessionSummary,
  type AgentTaskSummary,
} from '@/lib/agent-api'
import { cn } from '@/lib/utils'

import {
  extractEventPreview,
  formatCompactTime,
  inferMissingEventScopes,
  itemText,
  parseRelayEnvelope,
} from './agent-message-parser'
import { AgentPermissionCards } from './AgentPermissionCards'
import { AgentSessionControls } from './AgentSessionControls'

const ALL_SCOPES = '__all__'
const SHARED_SCOPE = '__shared__'
const DIRECT_SCOPE = '__direct__'

function mergeTextEvents(events: AgentEvent[]): AgentEvent[] {
  const merged: AgentEvent[] = []
  for (const event of events) {
    const item = event.items[0]
    const previous = merged[merged.length - 1]
    const previousItem = previous?.items[0]
    // ACP 的连续文本事件是流式增量，直接拼接；用户输入、工具、回传卡片、会话切换和消息类型切换都会分段。
    if (
      event.kind === 'step' &&
      event.items.length === 1 &&
      !item.display_kind &&
      (item.item_type === 'ReasoningItem' || item.item_type === 'AssistantMessageItem') &&
      (item.parts ?? []).every((part) => part.type === 'text') &&
      previous?.kind === 'step' &&
      previous.items.length === 1 &&
      !previousItem?.display_kind &&
      previous.scope_key === event.scope_key &&
      previousItem?.item_type === item.item_type &&
      previousItem.logical_turn_id === item.logical_turn_id &&
      (previousItem.parts ?? []).every((part) => part.type === 'text')
    ) {
      merged[merged.length - 1] = {
        ...previous,
        items: [
          {
            ...previousItem,
            summary_parts: [],
            parts: [],
            text_parts: [itemText(previousItem) + itemText(item)],
          },
        ],
      }
    } else {
      merged.push(event)
    }
  }
  return merged
}

function formatElapsed(seconds: number | null): string {
  if (seconds === null || Number.isNaN(seconds)) return ''
  const total = Math.round(seconds)
  if (total < 60) return `${total}s`
  const mins = Math.floor(total / 60)
  const rem = total % 60
  return `${mins}m${rem}s`
}

const VALID_PERMISSION_POLICIES = new Set<AgentPermissionPolicy>([
  'approval_required',
  'auto_accept_edits',
  'full_access',
])

function permissionPolicyMeta(policy: AgentPermissionPolicy, t: (key: string) => string) {
  if (policy === 'approval_required') {
    return {
      Icon: Lock,
      label: t('chat.agent.policyApprovalRequired'),
      description: t('chat.agent.policyApprovalRequiredDesc'),
    }
  }
  if (policy === 'auto_accept_edits') {
    return {
      Icon: PenLine,
      label: t('chat.agent.policyAutoAcceptEdits'),
      description: t('chat.agent.policyAutoAcceptEditsDesc'),
    }
  }
  return {
    Icon: ShieldOff,
    label: t('chat.agent.policyFullAccess'),
    description: t('chat.agent.policyFullAccessDesc'),
  }
}

function resolveScopeLabel(
  scopeKey: string,
  chatName: string | undefined,
  t: (key: string) => string
): string {
  if (chatName) return chatName
  if (scopeKey === ALL_SCOPES) return t('chat.agent.allSessions')
  if (scopeKey === SHARED_SCOPE) return t('chat.agent.sharedSession')
  if (scopeKey === DIRECT_SCOPE || !scopeKey) return t('chat.agent.directSession')
  return t('chat.agent.unknownChat')
}

function stateLight(state: string, failed: boolean): LightStatus {
  if (failed) return 'error'
  if (state === 'thinking' || state === 'tool') return 'mixed'
  if (state === 'paused') return 'off'
  return state === 'idle' ? 'off' : 'on'
}

function CopyButton({ text, className }: { text: string; className?: string }) {
  const { t } = useTranslation()
  const [copied, setCopied] = useState(false)
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  useEffect(() => {
    return () => {
      if (timerRef.current) clearTimeout(timerRef.current)
    }
  }, [])

  if (!text) return null

  const handleCopy = async () => {
    try {
      await navigator.clipboard?.writeText(text)
      setCopied(true)
      if (timerRef.current) clearTimeout(timerRef.current)
      timerRef.current = setTimeout(() => setCopied(false), 1500)
    } catch {
      // Clipboard API may be unavailable in non-secure contexts
    }
  }

  return (
    <button
      type="button"
      onClick={() => void handleCopy()}
      aria-label={copied ? t('chat.agent.copied') : t('chat.agent.copy')}
      title={copied ? t('chat.agent.copied') : t('chat.agent.copy')}
      className={cn(
        'text-muted-foreground hover:text-foreground hover:bg-muted/70 inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] transition-colors',
        'focus-visible:ring-ring focus-visible:ring-2 focus-visible:outline-none',
        className
      )}
    >
      {copied ? (
        <Check aria-hidden="true" className="size-3 text-emerald-600 dark:text-emerald-400" />
      ) : (
        <Copy aria-hidden="true" className="size-3" />
      )}
      <span>{copied ? t('chat.agent.copied') : t('chat.agent.copy')}</span>
    </button>
  )
}

function PlanStepList({ entries }: { entries: AgentPlanEntry[] }) {
  return (
    <ol className="space-y-1.5 text-xs">
      {entries.map((entry, index) => (
        <li key={`${index}-${entry.content}`} className="flex items-start gap-2">
          {entry.status === 'completed' ? (
            <Check
              aria-hidden="true"
              className="mt-0.5 size-3.5 shrink-0 text-emerald-600 dark:text-emerald-400"
            />
          ) : entry.status === 'in_progress' ? (
            <Loader2
              aria-hidden="true"
              className="text-primary mt-0.5 size-3.5 shrink-0 animate-spin"
            />
          ) : (
            <Circle
              aria-hidden="true"
              className="text-muted-foreground/60 mt-0.5 size-3.5 shrink-0"
            />
          )}
          <span
            className={cn(
              'min-w-0 flex-1 break-words',
              entry.status === 'completed' && 'text-muted-foreground line-through'
            )}
          >
            {entry.content}
          </span>
        </li>
      ))}
    </ol>
  )
}

function UserMessageContent({ text }: { text: string }) {
  const { t } = useTranslation()
  const [showRaw, setShowRaw] = useState(false)
  const parsed = useMemo(() => parseRelayEnvelope(text), [text])

  if (!parsed.isRelay) {
    return <div className="text-sm leading-7 break-words whitespace-pre-wrap">{text}</div>
  }

  return (
    <div className="space-y-2" data-agent-relay-envelope="true">
      <div className="flex flex-wrap items-center gap-1.5 text-xs">
        <Badge variant="secondary" className="px-1.5 py-0 text-[11px] font-medium">
          {t('chat.agent.relayBadge')}
        </Badge>
        {parsed.sourceName && (
          <span className="text-muted-foreground font-medium">
            {t('chat.agent.relayFrom', { name: parsed.sourceName })}
          </span>
        )}
        <button
          type="button"
          onClick={() => setShowRaw((current) => !current)}
          className="text-muted-foreground hover:text-foreground ml-auto inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] transition-colors focus-visible:ring-ring focus-visible:ring-2 focus-visible:outline-none"
        >
          <Code2 aria-hidden="true" className="size-3" />
          <span>{showRaw ? t('chat.agent.hideRaw') : t('chat.agent.showRaw')}</span>
        </button>
      </div>
      {parsed.body && (
        <div className="text-sm leading-7 break-words whitespace-pre-wrap">{parsed.body}</div>
      )}
      {(parsed.images.length > 0 || parsed.files.length > 0) && (
        <div className="flex flex-wrap gap-1.5 pt-0.5">
          {parsed.images.length > 0 && (
            <Badge variant="outline" className="gap-1 text-[11px] font-normal">
              <ImageIcon aria-hidden="true" className="size-3" />
              {t('chat.agent.imagesCount', { count: parsed.images.length })}
            </Badge>
          )}
          {parsed.files.map((file, idx) => (
            <Badge
              key={file.file_ref ?? file.name ?? idx}
              variant="outline"
              className="max-w-56 gap-1 truncate text-[11px] font-normal"
            >
              <FileText aria-hidden="true" className="size-3 shrink-0" />
              <span className="truncate">{file.name ?? file.file_ref ?? 'file'}</span>
            </Badge>
          ))}
        </div>
      )}
      {showRaw && (
        <pre className="bg-background/80 text-muted-foreground max-h-64 overflow-auto rounded-lg border px-3 py-2 font-mono text-[11px] leading-relaxed break-words whitespace-pre-wrap">
          {parsed.raw}
        </pre>
      )}
    </div>
  )
}

function HistoryItem({ item }: { item: AgentEvent['items'][number] }) {
  const { t } = useTranslation()

  if (item.display_kind === 'plan' && item.plan_entries?.length) {
    const completed = item.plan_entries.filter((entry) => entry.status === 'completed').length
    return (
      <details open className="group bg-muted/20 rounded-xl border text-sm">
        <summary className="flex cursor-pointer list-none items-center gap-2 px-3 py-2">
          <ListChecks aria-hidden="true" className="text-muted-foreground size-3.5 shrink-0" />
          <span className="min-w-0 flex-1 text-xs font-medium">{t('chat.agent.planTitle')}</span>
          <span className="text-muted-foreground text-xs tabular-nums">
            {completed}/{item.plan_entries.length}
          </span>
          <ChevronRight
            aria-hidden="true"
            className="text-muted-foreground size-3.5 transition-transform group-open:rotate-90"
          />
        </summary>
        <div className="border-t px-3 py-2">
          <PlanStepList entries={item.plan_entries} />
        </div>
      </details>
    )
  }

  if (
    item.tool_call ||
    item.item_type === 'FunctionCallOutputItem' ||
    item.display_kind === 'tool_result'
  ) {
    const failed = item.success === false
    const payloadText = item.tool_call
      ? JSON.stringify(item.tool_call.args, null, 2)
      : (item.output ?? '')
    return (
      <details
        className={cn(
          'group bg-muted/20 rounded-xl border text-sm',
          failed && 'border-destructive/30 bg-destructive/5'
        )}
      >
        <summary className="flex cursor-pointer list-none items-center gap-2 px-3 py-2">
          {item.tool_call ? (
            <Wrench aria-hidden="true" className="text-muted-foreground size-3.5 shrink-0" />
          ) : failed ? (
            <CircleAlert aria-hidden="true" className="text-destructive size-3.5 shrink-0" />
          ) : (
            <Check
              aria-hidden="true"
              className="size-3.5 shrink-0 text-emerald-600 dark:text-emerald-400"
            />
          )}
          <span className="min-w-0 flex-1 truncate font-mono text-xs">
            {item.tool_call?.func_name ?? item.tool_name}
          </span>
          <span className="text-muted-foreground text-xs">
            {t(
              item.tool_call
                ? 'chat.agent.toolCall'
                : failed
                  ? 'chat.agent.failed'
                  : 'chat.agent.toolResult'
            )}
          </span>
          <ChevronRight
            aria-hidden="true"
            className="text-muted-foreground size-3.5 transition-transform group-open:rotate-90"
          />
        </summary>
        <div className="relative border-t">
          {payloadText && (
            <div className="flex justify-end border-b px-2 py-1">
              <CopyButton text={payloadText} />
            </div>
          )}
          <pre className="max-h-80 overflow-auto px-3 py-2 font-mono text-xs leading-relaxed break-words whitespace-pre-wrap">
            {payloadText}
          </pre>
        </div>
      </details>
    )
  }

  const text = itemText(item)

  if (item.display_kind === 'agent_relay') {
    const targetLabel = item.relay_target_name || item.relay_target || t('chat.agent.unknownChat')
    const relayImages = item.relay_images ?? []
    const relayFiles = item.relay_files ?? []
    const failedFiles = item.relay_failed_files ?? []
    return (
      <div
        data-agent-relay="true"
        className="overflow-hidden rounded-xl border border-emerald-500/30 bg-emerald-500/[0.04] dark:border-emerald-400/25 dark:bg-emerald-400/[0.06]"
      >
        <div className="flex flex-wrap items-center gap-2 border-b border-emerald-500/20 px-3.5 py-2 text-xs">
          <CornerUpRight
            aria-hidden="true"
            className="size-3.5 shrink-0 text-emerald-600 dark:text-emerald-400"
          />
          <span className="font-medium text-emerald-800 dark:text-emerald-200">
            {t('chat.agent.relayTo', { name: targetLabel })}
          </span>
          {item.relay_id && (
            <span className="text-muted-foreground font-mono text-[11px]">
              #{item.relay_id.slice(0, 8)}
            </span>
          )}
          <div className="ml-auto">
            <CopyButton text={text} />
          </div>
        </div>
        <div className="space-y-2.5 px-3.5 py-3">
          {text && (
            <MarkdownRenderer
              content={text}
              untrusted
              className="text-sm leading-7 break-words [&>*:first-child]:mt-0 [&>*:last-child]:mb-0 [&_h1]:text-lg [&_h2]:text-base [&_h3]:text-sm [&_h4]:text-sm"
            />
          )}
          {(relayImages.length > 0 || relayFiles.length > 0 || failedFiles.length > 0) && (
            <div className="flex flex-wrap gap-1.5 pt-0.5">
              {relayImages.map((img, idx) => (
                <Badge
                  key={img.ref ?? img.name ?? idx}
                  variant="outline"
                  className="max-w-56 gap-1 truncate text-[11px] font-normal"
                >
                  <ImageIcon aria-hidden="true" className="size-3 shrink-0" />
                  <span className="truncate">{img.name || img.ref || 'image'}</span>
                </Badge>
              ))}
              {relayFiles.map((file, idx) => (
                <Badge
                  key={file.file_ref ?? file.name ?? idx}
                  variant="outline"
                  className="max-w-56 gap-1 truncate text-[11px] font-normal"
                >
                  <FileText aria-hidden="true" className="size-3 shrink-0" />
                  <span className="truncate">{file.name || file.file_ref || 'file'}</span>
                </Badge>
              ))}
              {failedFiles.length > 0 && (
                <Badge variant="destructive" className="gap-1 text-[11px] font-normal">
                  <CircleAlert aria-hidden="true" className="size-3 shrink-0" />
                  {t('chat.agent.failedAttachments')} ({failedFiles.length})
                </Badge>
              )}
            </div>
          )}
        </div>
      </div>
    )
  }

  if (!text) return null

  if (item.item_type === 'ReasoningItem') {
    const preview = text.split('\n').find((line) => line.trim()) ?? ''
    return (
      <details data-agent-thought="true" className="group bg-muted/20 rounded-xl border text-sm">
        <summary className="text-muted-foreground flex cursor-pointer list-none items-center gap-2 px-3 py-2">
          <ChevronRight
            aria-hidden="true"
            className="size-3.5 shrink-0 transition-transform group-open:rotate-90"
          />
          <BrainCircuit aria-hidden="true" className="size-3.5 shrink-0" />
          <span className="shrink-0 text-xs font-medium">{t('chat.agent.thought')}</span>
          <span className="min-w-0 flex-1 truncate text-xs group-open:hidden">{preview}</span>
        </summary>
        <p className="text-muted-foreground border-t px-3 py-2 font-mono text-xs leading-6 break-words whitespace-pre-wrap">
          {text}
        </p>
      </details>
    )
  }

  if (item.item_type === 'AssistantMessageItem') {
    return (
      <div className="bg-card/80 border-border/60 rounded-2xl border px-4 py-3">
        <MarkdownRenderer
          content={text}
          untrusted
          className="text-sm leading-7 break-words [&>*:first-child]:mt-0 [&>*:last-child]:mb-0 [&_h1]:text-lg [&_h2]:text-base [&_h3]:text-sm [&_h4]:text-sm"
        />
      </div>
    )
  }

  return <UserMessageContent text={text} />
}

export function AgentWorkspace({
  api,
  titleKey,
  embedded = false,
  framed = true,
}: {
  api: AgentApi
  titleKey: string
  embedded?: boolean
  framed?: boolean
}) {
  const { t } = useTranslation()
  const messageKey = 'chat.agent.message'
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [sendError, setSendError] = useState('')
  const [submitted, setSubmitted] = useState<AgentEvent[]>([])
  const [sessions, setSessions] = useState<AgentSessionSummary[]>([])
  const [selectedScope, setSelectedScope] = useState(ALL_SCOPES)
  const [sessionQuery, setSessionQuery] = useState('')
  const [mobileListOpen, setMobileListOpen] = useState(false)

  const [events, setEvents] = useState<AgentEvent[]>([])
  const [queued, setQueued] = useState<AgentEvent[]>([])
  const [activeTasks, setActiveTasks] = useState<AgentTaskSummary[]>([])
  const [queuedTasks, setQueuedTasks] = useState<AgentTaskSummary[]>([])
  const [pendingPermissions, setPendingPermissions] = useState<AgentPendingPermission[]>([])
  const [sessionScope, setSessionScope] = useState<'per_chat' | 'shared'>('per_chat')
  const [permissionPolicy, setPermissionPolicy] = useState<AgentPermissionPolicy | null>(null)
  const [maxConcurrent, setMaxConcurrent] = useState(1)
  const [activeTurnsCount, setActiveTurnsCount] = useState(0)
  const [pollError, setPollError] = useState('')
  const [actionNotice, setActionNotice] = useState('')
  const [state, setState] = useState('idle')
  const [pending, setPending] = useState(false)
  const [actionBusy, setActionBusy] = useState(false)
  const [busyPermissionIds, setBusyPermissionIds] = useState<ReadonlySet<string>>(() => new Set())
  const [permissionErrors, setPermissionErrors] = useState<Record<string, string>>({})
  const [legacySharedSessionPresent, setLegacySharedSessionPresent] = useState(false)
  const [legacyNoticeDismissed, setLegacyNoticeDismissed] = useState(false)
  const [replyToChat, setReplyToChat] = useState(false)
  const [staleDraftTarget, setStaleDraftTarget] = useState<{
    scopeKey: string
    label: string
  } | null>(null)
  const [showScrollToBottom, setShowScrollToBottom] = useState(false)

  const scrollRef = useRef<HTMLDivElement>(null)
  const scrollToBottomRef = useRef<HTMLButtonElement>(null)
  const formRef = useRef<HTMLFormElement>(null)
  const followRef = useRef(true)
  const tabRefs = useRef<Record<string, HTMLButtonElement | null>>({})
  const textRef = useRef(text)
  const sessionsRef = useRef(sessions)
  const selectedScopeRef = useRef(selectedScope)
  const cancelledTaskIdsRef = useRef<Set<string>>(new Set())
  useEffect(() => {
    textRef.current = text
    sessionsRef.current = sessions
    selectedScopeRef.current = selectedScope
  }, [text, sessions, selectedScope])

  const markDraftStaleIfNeeded = useCallback((lostScope: string) => {
    if (
      lostScope === ALL_SCOPES ||
      lostScope === SHARED_SCOPE ||
      lostScope === DIRECT_SCOPE ||
      !textRef.current.trim()
    ) {
      return
    }
    const prevSession = sessionsRef.current.find((session) => session.scope_key === lostScope)
    const label = prevSession?.chat_name || lostScope
    setStaleDraftTarget({ scopeKey: lostScope, label })
  }, [])

  const handleSessionsChange = useCallback(
    (nextSessions: AgentSessionSummary[]) => {
      const currentScope = selectedScopeRef.current
      if (
        currentScope !== ALL_SCOPES &&
        !nextSessions.some((session) => session.scope_key === currentScope)
      ) {
        markDraftStaleIfNeeded(currentScope)
        selectedScopeRef.current = ALL_SCOPES
        setSelectedScope(ALL_SCOPES)
        setReplyToChat(false)
      }
      sessionsRef.current = nextSessions
      setSessions(nextSessions)
    },
    [markDraftStaleIfNeeded]
  )

  useEffect(() => {
    const abort = new AbortController()
    let after = 0
    let generation = ''
    let timer: ReturnType<typeof setTimeout>
    const tick = async () => {
      try {
        const result = await api.events(after, abort.signal, generation || undefined)
        if (!abort.signal.aborted) {
          if (typeof result.history_generation === 'string' && result.history_generation) {
            generation = result.history_generation
          }
          if (result.history_reset) {
            setEvents(result.events)
            after =
              typeof result.history_next_index === 'number'
                ? result.history_next_index
                : result.events.length
                  ? result.events[result.events.length - 1].index + 1
                  : 0
          } else if (result.events.length) {
            setEvents((current) => {
              const merged = [...current, ...result.events]
              return merged.length > 2000 ? merged.slice(-2000) : merged
            })
            after = result.events[result.events.length - 1].index + 1
          } else if (
            typeof result.history_next_index === 'number' &&
            result.history_next_index > after
          ) {
            after = result.history_next_index
          }
          setQueued(result.queued)
          setState(result.state)
          setPending(result.pending)
          setPollError(result.error)
          if (result.sessions) handleSessionsChange(result.sessions)
          if (result.active_tasks) setActiveTasks(result.active_tasks)
          if (result.queued_tasks) setQueuedTasks(result.queued_tasks)
          if (result.pending_permissions) {
            setPendingPermissions(result.pending_permissions)
            const activeIds = new Set(result.pending_permissions.map((item) => item.request_id))
            setPermissionErrors((current) => {
              const keys = Object.keys(current)
              if (keys.every((id) => activeIds.has(id))) return current
              const next: Record<string, string> = {}
              for (const id of keys) {
                if (activeIds.has(id)) next[id] = current[id]
              }
              return next
            })
          }
          if (result.session_scope) setSessionScope(result.session_scope)
          if (typeof result.legacy_shared_session_present === 'boolean') {
            setLegacySharedSessionPresent(result.legacy_shared_session_present)
          }
          if (
            result.permission_policy &&
            VALID_PERMISSION_POLICIES.has(result.permission_policy)
          ) {
            setPermissionPolicy(result.permission_policy)
          }
          if (typeof result.max_concurrent_turns === 'number') {
            setMaxConcurrent(result.max_concurrent_turns)
          }
          if (typeof result.active_turns_count === 'number') {
            setActiveTurnsCount(result.active_turns_count)
          }
        }
      } catch (cause) {
        if (!abort.signal.aborted) setPollError(String(cause))
      } finally {
        if (!abort.signal.aborted) timer = setTimeout(() => void tick(), 1000)
      }
    }
    void tick()
    return () => {
      abort.abort()
      clearTimeout(timer)
    }
  }, [api, handleSessionsChange])

  const effectiveScope = useMemo(
    () =>
      selectedScope === ALL_SCOPES ||
      sessions.some((session) => session.scope_key === selectedScope)
        ? selectedScope
        : ALL_SCOPES,
    [selectedScope, sessions]
  )

  const targetScopeForSend =
    effectiveScope === ALL_SCOPES ||
    effectiveScope === SHARED_SCOPE ||
    effectiveScope === DIRECT_SCOPE
      ? ''
      : effectiveScope

  const sessionMap = useMemo(() => {
    const map = new Map<string, AgentSessionSummary>()
    for (const session of sessions) {
      map.set(session.scope_key, session)
    }
    return map
  }, [sessions])

  const selectedSession =
    effectiveScope === ALL_SCOPES ? null : (sessionMap.get(effectiveScope) ?? null)

  const committed = useMemo(() => new Set(events.map((event) => event.id)), [events])

  const combinedEvents = useMemo(() => {
    const deduped = [
      ...new Map(
        [...submitted, ...queued, ...events].map((event) => [event.id, event] as const)
      ).values(),
    ].sort((a, b) => Date.parse(a.time) - Date.parse(b.time))
    const scoped = inferMissingEventScopes(
      deduped,
      sessions,
      sessionScope,
      SHARED_SCOPE,
      DIRECT_SCOPE
    )
    return mergeTextEvents(scoped)
  }, [submitted, queued, events, sessions, sessionScope])

  const visible = useMemo(() => {
    if (effectiveScope === ALL_SCOPES) return combinedEvents
    return combinedEvents.filter((event) => {
      if (event.scope_key) return event.scope_key === effectiveScope
      if (event.chat_id) return event.chat_id === effectiveScope
      return effectiveScope === DIRECT_SCOPE || effectiveScope === SHARED_SCOPE
    })
  }, [combinedEvents, effectiveScope])

  const latestByScope = useMemo(() => {
    const map = new Map<string, { preview: string; time: string; count: number }>()
    for (const event of combinedEvents) {
      const sk = event.scope_key || event.chat_id || DIRECT_SCOPE
      const preview = extractEventPreview(event)
      const prev = map.get(sk)
      map.set(sk, {
        preview: preview || prev?.preview || '',
        time: event.time,
        count: (prev?.count ?? 0) + 1,
      })
    }
    return map
  }, [combinedEvents])

  const pendingPermissionsByScope = useMemo(() => {
    const counts = new Map<string, number>()
    for (const perm of pendingPermissions) {
      counts.set(perm.scope_key, (counts.get(perm.scope_key) ?? 0) + 1)
    }
    return counts
  }, [pendingPermissions])

  const tabs = useMemo(() => {
    const latestAll = combinedEvents[combinedEvents.length - 1]
    const list: Array<{
      scopeKey: string
      label: string
      state: string
      queuedCount: number
      preview: string
      lastTime: string
      pendingPermCount: number
      activeTool: string | null
    }> = [
      {
        scopeKey: ALL_SCOPES,
        label: t('chat.agent.allSessions'),
        state: activeTurnsCount > 0 ? state : 'idle',
        queuedCount: queuedTasks.length,
        preview: latestAll ? extractEventPreview(latestAll) : t('chat.agent.noEvents'),
        lastTime: latestAll?.time ?? '',
        pendingPermCount: pendingPermissions.length,
        activeTool: null,
      },
    ]
    for (const session of sessions) {
      const latest = latestByScope.get(session.scope_key)
      const livePreview =
        latest?.preview || (session.active_tool ? `⌘ ${session.active_tool}` : '')
      list.push({
        scopeKey: session.scope_key,
        label: resolveScopeLabel(session.scope_key, session.chat_name, t),
        state: session.state,
        queuedCount: session.queued_count,
        preview: livePreview,
        lastTime: latest?.time ?? '',
        pendingPermCount: pendingPermissionsByScope.get(session.scope_key) ?? 0,
        activeTool: session.active_tool,
      })
    }
    return list
  }, [
    combinedEvents,
    sessions,
    activeTurnsCount,
    state,
    queuedTasks.length,
    pendingPermissions.length,
    pendingPermissionsByScope,
    latestByScope,
    t,
  ])

  const filteredTabs = useMemo(() => {
    const q = sessionQuery.trim().toLowerCase()
    if (!q) return tabs
    return tabs.filter(
      (tab) =>
        tab.scopeKey === ALL_SCOPES ||
        tab.label.toLowerCase().includes(q) ||
        tab.scopeKey.toLowerCase().includes(q)
    )
  }, [tabs, sessionQuery])

  const scopedActiveTasks = useMemo(
    () =>
      effectiveScope === ALL_SCOPES
        ? activeTasks
        : activeTasks.filter((task) => task.scope_key === effectiveScope),
    [activeTasks, effectiveScope]
  )

  const scopedQueuedTasks = useMemo(
    () =>
      effectiveScope === ALL_SCOPES
        ? queuedTasks
        : queuedTasks.filter((task) => task.scope_key === effectiveScope),
    [queuedTasks, effectiveScope]
  )

  const scopedPermissions = useMemo(
    () =>
      effectiveScope === ALL_SCOPES
        ? pendingPermissions
        : pendingPermissions.filter((item) => item.scope_key === effectiveScope),
    [pendingPermissions, effectiveScope]
  )

  const activePlanSessions = useMemo(() => {
    const candidates = selectedSession ? [selectedSession] : sessions
    return candidates.filter((session) => session.plan.length > 0)
  }, [selectedSession, sessions])

  const showLivePanel =
    scopedPermissions.length > 0 ||
    scopedActiveTasks.length > 0 ||
    scopedQueuedTasks.length > 0 ||
    activePlanSessions.length > 0

  useEffect(() => {
    if (followRef.current && scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight
      setShowScrollToBottom(false)
    }
  }, [visible, pending, effectiveScope])

  useEffect(() => {
    if (!showScrollToBottom && document.activeElement === scrollToBottomRef.current) {
      scrollRef.current?.focus({ preventScroll: true })
    }
  }, [showScrollToBottom])

  const handleSelectScope = (scopeKey: string) => {
    if (scopeKey === selectedScopeRef.current) {
      setMobileListOpen(false)
      return
    }
    selectedScopeRef.current = scopeKey
    setSelectedScope(scopeKey)
    setReplyToChat(false)
    setStaleDraftTarget(null)
    setSendError('')
    followRef.current = true
    setMobileListOpen(false)
  }

  const handleTabKeyDown = (
    event: KeyboardEvent<HTMLButtonElement>,
    currentIndex: number,
    list: typeof tabs
  ) => {
    let nextIndex = -1
    if (event.key === 'ArrowRight' || event.key === 'ArrowDown') {
      nextIndex = (currentIndex + 1) % list.length
    } else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') {
      nextIndex = (currentIndex - 1 + list.length) % list.length
    } else if (event.key === 'Home') {
      nextIndex = 0
    } else if (event.key === 'End') {
      nextIndex = list.length - 1
    }
    if (nextIndex < 0) return
    event.preventDefault()
    const nextTab = list[nextIndex]
    handleSelectScope(nextTab.scopeKey)
    const button = tabRefs.current[nextTab.scopeKey]
    button?.focus()
    button?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }

  const handleTogglePause = async (operation: 'pause' | 'resume') => {
    setActionBusy(true)
    try {
      const controller = new AbortController()
      const result =
        operation === 'resume'
          ? await api.resume(controller.signal)
          : await api.pause(controller.signal)
      setState(operation === 'pause' ? 'paused' : result.agent_state)
      setPollError(result.error)
    } catch (cause) {
      setPollError(String(cause))
    } finally {
      setActionBusy(false)
    }
  }

  const handleCancelTask = async (taskId: string, scopeKey?: string) => {
    setActionBusy(true)
    try {
      const res = await api.cancel({ taskId, scopeKey })
      if (taskId) {
        const cancelled = cancelledTaskIdsRef.current
        cancelled.add(taskId)
        if (cancelled.size > 128) {
          const oldest = cancelled.values().next().value
          if (oldest !== undefined) cancelled.delete(oldest)
        }
        setSubmitted((current) => current.filter((item) => item.id !== taskId))
      }
      if (res.session_detached) {
        setActionNotice('取消请求未获外部 Agent 确认，已摘除原会话绑定，后续将开启新会话。')
      } else if (res.acknowledged === false) {
        setActionNotice('取消请求未获远端确认（本轮可能已在取消前结束），原会话绑定已保留。')
      } else {
        setActionNotice('')
      }
      setPollError('')
    } catch (cause) {
      setActionNotice(String(cause))
    } finally {
      setActionBusy(false)
    }
  }

  const handleResetSession = async (scopeKey: string) => {
    setActionBusy(true)
    try {
      await api.resetSession(scopeKey)
      setPollError('')
      if (selectedScopeRef.current === scopeKey) {
        markDraftStaleIfNeeded(scopeKey)
        selectedScopeRef.current = ALL_SCOPES
        setSelectedScope(ALL_SCOPES)
        setReplyToChat(false)
      }
    } catch (cause) {
      setPollError(String(cause))
    } finally {
      setActionBusy(false)
    }
  }

  const handleRespondPermission = async (
    requestId: string,
    decision: AgentPermissionDecision,
    optionId?: string
  ) => {
    setBusyPermissionIds((current) => {
      const next = new Set(current)
      next.add(requestId)
      return next
    })
    try {
      await api.respondPermission(requestId, decision, optionId ?? '')
      setPendingPermissions((current) =>
        current.filter((item) => item.request_id !== requestId)
      )
      setPermissionErrors((current) => {
        if (!(requestId in current)) return current
        const next = { ...current }
        delete next[requestId]
        return next
      })
      setPollError('')
    } catch (cause) {
      setPermissionErrors((current) => ({ ...current, [requestId]: String(cause) }))
    } finally {
      setBusyPermissionIds((current) => {
        const next = new Set(current)
        next.delete(requestId)
        return next
      })
    }
  }

  const handleChangeSessionMode = async (scopeKey: string, modeId: string) => {
    setActionBusy(true)
    try {
      const result = await api.setSessionMode(scopeKey, modeId)
      const effectiveModeId = result.mode_id || modeId
      setSessions((current) =>
        current.map((session) =>
          session.scope_key === scopeKey &&
          (!result.session_id || session.external_session_id === result.session_id)
            ? {
                ...session,
                ...(session.modes
                  ? { modes: { ...session.modes, current_mode_id: effectiveModeId } }
                  : {}),
                ...(Array.isArray(result.config_options)
                  ? { config_options: result.config_options }
                  : {}),
              }
            : session
        )
      )
      setPollError('')
    } catch (cause) {
      setPollError(String(cause))
    } finally {
      setActionBusy(false)
    }
  }

  const handleChangeSessionConfig = async (
    scopeKey: string,
    configId: string,
    value: string | boolean
  ) => {
    setActionBusy(true)
    try {
      const result = await api.setSessionConfig(scopeKey, configId, value)
      const effectiveValue = result.value ?? value
      setSessions((current) =>
        current.map((session) => {
          if (session.scope_key !== scopeKey) return session
          if (result.session_id && session.external_session_id !== result.session_id) return session
          const nextModes =
            result.mode_id && session.modes
              ? { ...session.modes, current_mode_id: result.mode_id }
              : session.modes
          if (Array.isArray(result.config_options)) {
            return { ...session, modes: nextModes, config_options: result.config_options }
          }
          return {
            ...session,
            modes: nextModes,
            config_options: (session.config_options ?? []).map((opt) =>
              opt.id === configId ? { ...opt, current_value: effectiveValue } : opt
            ),
          }
        })
      )
      setPollError('')
    } catch (cause) {
      setPollError(String(cause))
    } finally {
      setActionBusy(false)
    }
  }

  const willReplyToChat = Boolean(targetScopeForSend && replyToChat)

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!text.trim() || busy || staleDraftTarget !== null) return
    setBusy(true)
    setSendError('')
    try {
      const sent = willReplyToChat
        ? await api.message(text, targetScopeForSend, true)
        : await api.message(text, targetScopeForSend)
      if (!cancelledTaskIdsRef.current.delete(sent.id)) {
        setSubmitted((current) => [
          ...current,
          {
            id: sent.id,
            backend: sent.backend,
            scope_key: sent.scope_key,
            chat_id: sent.chat_id,
            chat_name: sent.chat_name,
            index: -1,
            time: new Date().toISOString(),
            kind: 'user',
            items: [{ item_type: 'UserMessageItem', parts: [{ type: 'text', text }] }],
          },
        ])
      }
      textRef.current = ''
      setText('')
      setStaleDraftTarget(null)
      followRef.current = true
    } catch (cause) {
      setSendError(String(cause))
    } finally {
      setBusy(false)
    }
  }

  const handleComposerKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault()
      // 兼顾标准 IME 与 Safari WebKit 165004（keyCode === 229）组合确认键，防止选词回车误发送。
      if (event.nativeEvent.isComposing || event.keyCode === 229) {
        return
      }
      if (!text.trim() || busy || staleDraftTarget !== null) return
      formRef.current?.requestSubmit()
    }
  }

  const scrollToLatest = () => {
    followRef.current = true
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight
    }
    setShowScrollToBottom(false)
  }

  const useSplitSidebar = !embedded && sessions.length > 0
  const activeHeaderTitle = selectedSession
    ? resolveScopeLabel(selectedSession.scope_key, selectedSession.chat_name, t)
    : useSplitSidebar
      ? t('chat.agent.allSessions')
      : t(titleKey)

  const sendTargetLabel = selectedSession
    ? resolveScopeLabel(selectedSession.scope_key, selectedSession.chat_name, t)
    : sessionScope === 'shared'
      ? t('chat.agent.sharedSession')
      : t('chat.agent.directSession')

  const selectedSessionTokens = useMemo(() => {
    const usage = selectedSession?.usage
    if (!usage) return null
    if (typeof usage.total_tokens === 'number' && usage.total_tokens > 0) {
      return t('chat.agent.tokensBadge', { count: usage.total_tokens.toLocaleString() })
    }
    if (typeof usage.context_used === 'number' && usage.context_used > 0) {
      return typeof usage.context_size === 'number' && usage.context_size > 0
        ? `${usage.context_used.toLocaleString()} / ${usage.context_size.toLocaleString()}`
        : t('chat.agent.tokensBadge', { count: usage.context_used.toLocaleString() })
    }
    return null
  }, [selectedSession, t])

  const statusSubtitle = (
    <div role="status" className="flex flex-wrap items-center gap-1.5 text-xs">
      <span className="inline-flex items-center gap-1.5">
        <StatusLight status={stateLight(state, Boolean(pollError))} decorative />
        <span>{t(`chat.agent.${state}`)}</span>
      </span>
      <Badge variant="outline" className="py-0 text-[11px]">
        ACP
      </Badge>
      <Badge variant="secondary" className="py-0 text-[11px]">
        {sessionScope === 'per_chat' ? t('chat.agent.scopePerChat') : t('chat.agent.scopeShared')}
      </Badge>
      {permissionPolicy &&
        (() => {
          const { Icon, label, description } = permissionPolicyMeta(permissionPolicy, t)
          return (
            <Badge
              variant="outline"
              title={description}
              data-permission-policy={permissionPolicy}
              className="gap-1 py-0 text-[11px]"
            >
              <Icon aria-hidden="true" className="size-3" />
              {label}
            </Badge>
          )
        })()}
      {(maxConcurrent > 1 || activeTurnsCount > 0) && (
        <Badge variant="outline" className="py-0 text-[11px] tabular-nums">
          {t('chat.agent.concurrencyBadge', {
            active: activeTurnsCount,
            max: maxConcurrent,
          })}
        </Badge>
      )}
      {selectedSessionTokens && (
        <Badge variant="outline" className="py-0 text-[11px] tabular-nums">
          {selectedSessionTokens}
        </Badge>
      )}
      <span className="text-muted-foreground tabular-nums">
        {t('chat.agent.eventCount', { count: visible.length })}
      </span>
    </div>
  )

  const headerActions = (
    <div className="flex flex-wrap items-center gap-1.5">
      {state === 'paused' ? (
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={actionBusy}
          onClick={() => void handleTogglePause('resume')}
        >
          <Play aria-hidden="true" className="mr-1 size-3" />
          {t('chat.agent.resume')}
        </Button>
      ) : (
        state !== 'disabled' && (
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={actionBusy}
            onClick={() => void handleTogglePause('pause')}
          >
            <Pause aria-hidden="true" className="mr-1 size-3" />
            {t('chat.agent.pause')}
          </Button>
        )
      )}
      {selectedSession && (
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={actionBusy}
          aria-label={`${t('chat.agent.resetSession')} ${resolveScopeLabel(selectedSession.scope_key, selectedSession.chat_name, t)}`}
          onClick={() => void handleResetSession(selectedSession.scope_key)}
        >
          <RotateCcw aria-hidden="true" className="mr-1 size-3" />
          {t('chat.agent.resetSession')}
        </Button>
      )}
    </div>
  )

  const mainPaneContent = (
    <>
      <ConversationHeader
        title={
          <div className="flex min-w-0 items-center gap-2">
            {useSplitSidebar && (
              <Button
                type="button"
                size="sm"
                variant="ghost"
                className="h-7 shrink-0 px-2 md:hidden"
                aria-label={t('chat.agent.sessions')}
                onClick={() => setMobileListOpen(true)}
              >
                <PanelLeft aria-hidden="true" className="size-4" />
              </Button>
            )}
            <h1 className="truncate text-base font-semibold">{activeHeaderTitle}</h1>
          </div>
        }
        subtitle={statusSubtitle}
        avatar={
          <ConversationAvatar
            name={activeHeaderTitle}
            bot={!selectedSession || selectedSession.scope_key === SHARED_SCOPE}
          />
        }
        actions={headerActions}
      />

      {embedded && sessions.length > 0 && (
        <div
          role="tablist"
          aria-label={t('chat.agent.sessionsLabel')}
          className="bg-muted/5 flex flex-nowrap items-center gap-1 overflow-x-auto border-b px-4"
        >
          {tabs.map((tab, index) => {
            const selected = tab.scopeKey === effectiveScope
            return (
              <button
                key={tab.scopeKey}
                ref={(node) => {
                  tabRefs.current[tab.scopeKey] = node
                }}
                type="button"
                role="tab"
                aria-selected={selected}
                tabIndex={selected ? 0 : -1}
                onKeyDown={(event) => handleTabKeyDown(event, index, tabs)}
                onClick={(event) => {
                  handleSelectScope(tab.scopeKey)
                  event.currentTarget.scrollIntoView({ block: 'nearest', inline: 'nearest' })
                }}
                className={cn(
                  'relative flex shrink-0 items-center gap-1.5 border-b-2 border-transparent px-3 py-2 text-xs whitespace-nowrap transition-colors',
                  'focus-visible:ring-ring focus-visible:ring-2 focus-visible:outline-none',
                  selected
                    ? 'border-primary text-foreground font-medium'
                    : 'text-muted-foreground hover:text-foreground'
                )}
              >
                {tab.state !== 'idle' && (
                  <StatusLight status={stateLight(tab.state, false)} decorative />
                )}
                <span className="max-w-44 truncate">{tab.label}</span>
                {tab.queuedCount > 0 && (
                  <Badge variant="secondary" className="px-1.5 py-0 text-[10px] tabular-nums">
                    {tab.queuedCount}
                  </Badge>
                )}
              </button>
            )
          })}
        </div>
      )}

      {selectedSession && (
        <AgentSessionControls
          session={selectedSession}
          disabled={actionBusy}
          onChangeMode={(scopeKey, modeId) => void handleChangeSessionMode(scopeKey, modeId)}
          onChangeConfig={(scopeKey, configId, value) =>
            void handleChangeSessionConfig(scopeKey, configId, value)
          }
        />
      )}

      {legacySharedSessionPresent && !legacyNoticeDismissed && (
        <div
          role="status"
          data-legacy-shared-session-notice="true"
          className="flex items-center justify-between gap-2 border-b border-blue-500/30 bg-blue-500/10 px-5 py-2 text-xs text-blue-900 dark:text-blue-200"
        >
          <span>
            检测到旧版本留下的共享会话（session_id），当前配置为按聊天隔离（per_chat），旧共享上下文不会自动加载。如需继续沿用原共享会话，请在设置中将 agent.session_scope 切回 shared。
          </span>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            aria-label="关闭旧共享会话提示"
            className="h-6 shrink-0 px-2 text-xs"
            onClick={() => setLegacyNoticeDismissed(true)}
          >
            关闭
          </Button>
        </div>
      )}

      {actionNotice && (
        <div
          role="status"
          className="flex items-center justify-between gap-2 border-b border-amber-500/30 bg-amber-500/10 px-5 py-2 text-xs text-amber-800 dark:text-amber-200"
        >
          <span>{actionNotice}</span>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            className="h-6 px-2 text-xs"
            onClick={() => setActionNotice('')}
          >
            ×
          </Button>
        </div>
      )}

      {Object.entries(permissionErrors).map(([reqId, msg]) => (
        <div
          key={reqId}
          role="status"
          data-permission-error={reqId}
          className="bg-amber-500/10 text-amber-700 dark:text-amber-300 flex items-center justify-between gap-2 border-b px-5 py-2 text-xs"
        >
          <span>{msg}</span>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            className="h-6 px-2 text-xs"
            onClick={() =>
              setPermissionErrors((current) => {
                const next = { ...current }
                delete next[reqId]
                return next
              })
            }
          >
            ×
          </Button>
        </div>
      ))}

      {showLivePanel && (
        <div className="bg-muted/10 space-y-2 border-b px-5 py-3">
          <AgentPermissionCards
            permissions={scopedPermissions}
            busyRequestIds={busyPermissionIds}
            resolveScopeLabel={(scopeKey, chatName) => resolveScopeLabel(scopeKey, chatName, t)}
            onRespond={(requestId, decision, optionId) =>
              void handleRespondPermission(requestId, decision, optionId)
            }
          />

          {scopedActiveTasks.length > 0 && (
            <ul className="space-y-1.5">
              {scopedActiveTasks.map((task) => {
                const label = resolveScopeLabel(task.scope_key, task.chat_name, t)
                const taskSession = sessions.find((item) => item.scope_key === task.scope_key)
                const liveThought = taskSession?.last_thought?.trim()
                const totalTokens = taskSession?.usage?.total_tokens
                const contextUsed = taskSession?.usage?.context_used
                const contextSize = taskSession?.usage?.context_size
                const displayedTokens =
                  typeof totalTokens === 'number' && totalTokens > 0
                    ? totalTokens
                    : typeof contextUsed === 'number' && contextUsed > 0
                      ? contextUsed
                      : null
                return (
                  <li
                    key={task.task_id}
                    className="bg-background flex flex-wrap items-center gap-2 rounded-lg border px-3 py-2 text-xs"
                  >
                    <Loader2
                      aria-hidden="true"
                      className="text-primary size-3.5 shrink-0 animate-spin"
                    />
                    <Badge variant="outline" className="shrink-0">
                      {label}
                    </Badge>
                    <span className="min-w-0 flex-1 truncate">
                      {task.summary || t('chat.agent.running')}
                    </span>
                    {task.active_tool && (
                      <Badge variant="secondary" className="max-w-40 truncate font-mono text-[11px]">
                        <Wrench aria-hidden="true" className="mr-1 size-3 shrink-0" />
                        {task.active_tool}
                      </Badge>
                    )}
                    {displayedTokens !== null && (
                      <Badge variant="outline" className="shrink-0 text-[11px] tabular-nums">
                        {typeof totalTokens === 'number' && totalTokens > 0
                          ? t('chat.agent.tokensBadge', { count: displayedTokens.toLocaleString() })
                          : typeof contextSize === 'number' && contextSize > 0
                            ? `${displayedTokens.toLocaleString()} / ${contextSize.toLocaleString()}`
                            : t('chat.agent.tokensBadge', { count: displayedTokens.toLocaleString() })}
                      </Badge>
                    )}
                    {task.elapsed_sec !== null && (
                      <span className="text-muted-foreground shrink-0 tabular-nums">
                        {formatElapsed(task.elapsed_sec)}
                      </span>
                    )}
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={actionBusy}
                      aria-label={`${t('chat.agent.cancelTask')} ${label}`}
                      onClick={() => void handleCancelTask(task.task_id, task.scope_key)}
                    >
                      <Square aria-hidden="true" className="mr-1 size-3" />
                      {t('chat.agent.cancelTask')}
                    </Button>
                    {liveThought && (
                      <p className="text-muted-foreground w-full truncate pl-5 text-[11px]">
                        {liveThought}
                      </p>
                    )}
                  </li>
                )
              })}
            </ul>
          )}

          {scopedQueuedTasks.length > 0 && (
            <ul className="space-y-1">
              {scopedQueuedTasks.map((task) => {
                const label = resolveScopeLabel(task.scope_key, task.chat_name, t)
                return (
                  <li
                    key={task.task_id}
                    className="bg-muted/30 flex flex-wrap items-center gap-2 rounded-lg border px-3 py-1.5 text-xs"
                  >
                    <Badge variant="secondary" className="shrink-0 tabular-nums">
                      #{task.queue_position ?? '?'}
                    </Badge>
                    <Badge variant="outline" className="shrink-0">
                      {label}
                    </Badge>
                    <span className="text-muted-foreground min-w-0 flex-1 truncate">
                      {task.summary || t('chat.agent.queued')}
                    </span>
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      disabled={actionBusy}
                      aria-label={`${t('chat.agent.cancelTask')} ${label} #${task.queue_position ?? ''}`}
                      onClick={() => void handleCancelTask(task.task_id, task.scope_key)}
                    >
                      {t('chat.agent.cancelTask')}
                    </Button>
                  </li>
                )
              })}
            </ul>
          )}

          {activePlanSessions.map((session) => (
            <div key={`plan-${session.scope_key}`} className="bg-background rounded-lg border px-3 py-2">
              <div className="text-muted-foreground mb-1.5 flex items-center gap-2 text-xs font-medium">
                <ListChecks aria-hidden="true" className="size-3.5" />
                <span>{t('chat.agent.planTitle')}</span>
                {effectiveScope === ALL_SCOPES && (
                  <Badge variant="outline">
                    {resolveScopeLabel(session.scope_key, session.chat_name, t)}
                  </Badge>
                )}
              </div>
              <PlanStepList entries={session.plan} />
            </div>
          ))}
        </div>
      )}

      <div className="relative flex min-h-0 flex-1 flex-col">
        <div
          ref={scrollRef}
          tabIndex={-1}
          className="min-h-0 flex-1 overflow-y-auto px-4 py-5 pb-12 outline-none md:px-6"
          onScroll={(event) => {
            const element = event.currentTarget
            const distanceFromBottom =
              element.scrollHeight - element.scrollTop - element.clientHeight
            followRef.current = distanceFromBottom < 80
            setShowScrollToBottom(distanceFromBottom > 140)
          }}
        >
          <div className="mx-auto max-w-4xl space-y-4">
            {pollError && (
              <Alert variant="destructive">
                <CircleAlert aria-hidden="true" className="size-4" />
                <AlertDescription className="break-words">{pollError}</AlertDescription>
              </Alert>
            )}

            {!visible.length && !pollError && (
              <div className="text-muted-foreground flex min-h-60 flex-col items-center justify-center gap-3">
                <BrainCircuit aria-hidden="true" className="size-8 opacity-40" />
                <p className="text-sm">{t('chat.agent.noEvents')}</p>
              </div>
            )}

            {visible.map((event) => {
              const isUser = event.kind === 'user'
              const eventScopeLabel =
                effectiveScope === ALL_SCOPES && (event.chat_name || event.scope_key)
                  ? resolveScopeLabel(event.scope_key ?? '', event.chat_name, t)
                  : ''
              const hasRelayCard = event.items.some((it) => it.display_kind === 'agent_relay')
              const copyableAssistantText =
                !isUser && !hasRelayCard
                  ? event.items
                      .filter((it) => it.item_type === 'AssistantMessageItem')
                      .map((it) => itemText(it))
                      .filter(Boolean)
                      .join('\n\n')
                  : ''

              if (isUser) {
                return (
                  <article key={event.id} className="flex justify-end">
                    <div className="border-primary/20 bg-primary/[0.06] w-full max-w-3xl rounded-2xl border px-4 py-3">
                      <header className="text-muted-foreground mb-1.5 flex flex-wrap items-center gap-2 text-xs">
                        <MessageSquare aria-hidden="true" className="text-primary size-3.5" />
                        <span className="text-primary font-medium">
                          {t('chat.agent.userMessage')}
                        </span>
                        {eventScopeLabel && (
                          <Badge variant="outline" className="max-w-44 truncate py-0 text-[11px]">
                            {eventScopeLabel}
                          </Badge>
                        )}
                        {!committed.has(event.id) && (
                          <Badge variant="secondary" className="py-0 text-[11px]">
                            {t('chat.agent.queued')}
                          </Badge>
                        )}
                        <time
                          dateTime={event.time}
                          title={new Date(event.time).toLocaleString()}
                          className="ml-auto tabular-nums"
                        >
                          {formatCompactTime(event.time)}
                        </time>
                      </header>
                      <div className="space-y-2">
                        {event.items.map((item, index) => (
                          <HistoryItem key={index} item={item} />
                        ))}
                      </div>
                    </div>
                  </article>
                )
              }

              return (
                <article key={event.id} className="flex items-start gap-3">
                  <div className="mt-0.5 hidden shrink-0 sm:block">
                    <ConversationAvatar name="Agent" bot />
                  </div>
                  <div className="min-w-0 flex-1 space-y-2">
                    <header className="text-muted-foreground flex flex-wrap items-center gap-2 text-xs">
                      <span className="text-foreground font-medium">
                        {t(
                          event.kind === 'system'
                            ? 'chat.agent.systemEvent'
                            : 'chat.agent.stepEvent'
                        )}
                      </span>
                      {eventScopeLabel && (
                        <Badge variant="outline" className="max-w-44 truncate py-0 text-[11px]">
                          {eventScopeLabel}
                        </Badge>
                      )}
                      <time
                        dateTime={event.time}
                        title={new Date(event.time).toLocaleString()}
                        className="tabular-nums"
                      >
                        {formatCompactTime(event.time)}
                      </time>
                      {copyableAssistantText && (
                        <div className="ml-auto">
                          <CopyButton text={copyableAssistantText} />
                        </div>
                      )}
                    </header>
                    <div className="space-y-2">
                      {event.items.map((item, index) => (
                        <HistoryItem key={index} item={item} />
                      ))}
                    </div>
                  </div>
                </article>
              )
            })}

            {(effectiveScope === ALL_SCOPES ? pending : scopedActiveTasks.length > 0) &&
              state !== 'paused' && (
                <div className="text-muted-foreground flex items-center gap-2 pl-2 text-sm sm:pl-11">
                  <span
                    aria-hidden="true"
                    className="bg-primary size-1.5 animate-pulse rounded-full"
                  />
                  {t('chat.agent.running')}
                </div>
              )}
          </div>
        </div>

        {showScrollToBottom && (
          <Button
            ref={scrollToBottomRef}
            type="button"
            size="sm"
            variant="secondary"
            onClick={scrollToLatest}
            className="absolute right-6 bottom-3 z-10 rounded-full shadow-md"
          >
            <ArrowDown aria-hidden="true" className="mr-1 size-3.5" />
            {t('chat.agent.scrollToBottom')}
          </Button>
        )}
      </div>

      {staleDraftTarget && (
        <div
          role="alert"
          className="flex flex-wrap items-center gap-2 border-t border-amber-500/30 bg-amber-500/5 px-4 py-2 text-xs text-amber-700 dark:text-amber-300"
        >
          <span className="min-w-0 flex-1">
            原目标会话（{staleDraftTarget.label}）已消失，草稿已保留。请重新选择目标会话，或确认改发至当前目标。
          </span>
          <Button
            type="button"
            size="sm"
            variant="outline"
            className="h-6 px-2 text-xs"
            onClick={() => setStaleDraftTarget(null)}
          >
            确认改发至当前目标
          </Button>
        </div>
      )}
      <div
        data-composer-target-bar="true"
        data-target-scope={
          targetScopeForSend || (sessionScope === 'shared' ? SHARED_SCOPE : DIRECT_SCOPE)
        }
        data-reply-to-chat={willReplyToChat ? 'true' : 'false'}
        className={cn(
          'flex flex-wrap items-center justify-between gap-2 border-t px-4 py-2 text-xs',
          willReplyToChat
            ? 'bg-amber-500/10 text-amber-800 dark:text-amber-200'
            : 'bg-muted/20 text-muted-foreground'
        )}
      >
        <span className="min-w-0 truncate">
          {targetScopeForSend ? (
            willReplyToChat ? (
              <>
                目标会话：<strong className="font-medium text-foreground">{sendTargetLabel}</strong>
                （已开启回传：回复将发回原聊天）
              </>
            ) : (
              <>
                目标会话：<strong className="font-medium text-foreground">{sendTargetLabel}</strong>
                （共用该聊天上下文，结果仅在 WebUI 显示，不发回原聊天）
              </>
            )
          ) : (
            <>
              当前发往：<strong className="font-medium text-foreground">{sendTargetLabel}</strong>
              （仅在 WebUI 显示）
            </>
          )}
        </span>
        {targetScopeForSend && (
          <label className="flex shrink-0 cursor-pointer items-center gap-1.5 select-none">
            <input
              type="checkbox"
              checked={replyToChat}
              disabled={busy}
              onChange={(event) => setReplyToChat(event.target.checked)}
              className="accent-primary size-3.5 rounded"
            />
            <span>允许将回复发回原聊天</span>
          </label>
        )}
      </div>
      <div className="border-t px-4 py-3">
        <form ref={formRef} onSubmit={(event) => void handleSubmit(event)}>
          <MessageComposerFrame
            tools={
              <Badge variant="outline" className="max-w-52 truncate text-[11px] font-normal">
                {t('chat.agent.sendTarget', { name: sendTargetLabel })}
              </Badge>
            }
            hint={t('chat.agent.composerHint')}
            submit={
              <Button
                type="submit"
                size="sm"
                disabled={busy || !text.trim() || staleDraftTarget !== null}
              >
                <Send aria-hidden="true" className="mr-1.5 size-3.5" />
                {t('chat.agent.send')}
              </Button>
            }
          >
            <textarea
              value={text}
              onChange={(event) => {
                const nextText = event.target.value
                textRef.current = nextText
                setText(nextText)
                if (!nextText.trim()) {
                  setStaleDraftTarget(null)
                }
              }}
              onKeyDown={handleComposerKeyDown}
              disabled={busy}
              rows={2}
              placeholder={t(messageKey)}
              aria-label={t(messageKey)}
              className="placeholder:text-muted-foreground h-auto max-h-40 min-h-[2.75rem] w-full resize-none bg-transparent text-sm leading-relaxed outline-none [field-sizing:content]"
            />
          </MessageComposerFrame>
        </form>
        {sendError && (
          <p role="alert" className="text-destructive mt-2 text-sm">
            {sendError}
          </p>
        )}
      </div>
    </>
  )

  const mainPaneClass = cn(
    'flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden',
    useSplitSidebar && mobileListOpen && 'hidden md:flex'
  )

  const mainPane = framed ? (
    <PageFrame className={mainPaneClass}>{mainPaneContent}</PageFrame>
  ) : (
    <div className={mainPaneClass}>{mainPaneContent}</div>
  )

  if (!useSplitSidebar) {
    return (
      <div
        className="flex h-full min-h-0 flex-col overflow-hidden"
        data-agent-workspace-layout={embedded ? 'embedded' : 'single'}
      >
        {mainPane}
      </div>
    )
  }

  const sidebarContent = (
    <>
      <div className="flex items-center justify-between gap-2 border-b px-4 py-3">
        <div className="flex min-w-0 items-center gap-2">
          <StatusLight status={stateLight(state, Boolean(pollError))} decorative />
          <span className="truncate text-sm font-semibold">{t(titleKey)}</span>
        </div>
        <Badge variant="secondary" className="shrink-0 tabular-nums text-[11px]">
          {sessions.length}
        </Badge>
      </div>
      <div data-conversation-sidebar-search="true">
        <div className="relative">
          <Search
            aria-hidden="true"
            className="text-muted-foreground pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2"
          />
          <Input
            type="search"
            value={sessionQuery}
            onChange={(event) => setSessionQuery(event.target.value)}
            placeholder={t('chat.agent.searchSessions')}
            aria-label={t('chat.agent.searchSessions')}
            className="h-8 pl-8 pr-7 text-xs"
          />
          {sessionQuery && (
            <button
              type="button"
              onClick={() => setSessionQuery('')}
              aria-label="Clear"
              className="text-muted-foreground hover:text-foreground absolute top-1/2 right-2 -translate-y-1/2"
            >
              <X aria-hidden="true" className="size-3.5" />
            </button>
          )}
        </div>
      </div>
      <div
        role="tablist"
        aria-orientation="vertical"
        aria-label={t('chat.agent.sessionsLabel')}
        className="min-h-0 flex-1 space-y-1 overflow-y-auto p-2"
      >
        {filteredTabs.map((tab, index) => {
          const selected = tab.scopeKey === effectiveScope
          return (
            <button
              key={tab.scopeKey}
              ref={(node) => {
                tabRefs.current[tab.scopeKey] = node
              }}
              type="button"
              role="tab"
              aria-label={tab.label}
              aria-selected={selected}
              tabIndex={selected ? 0 : -1}
              onKeyDown={(event) => handleTabKeyDown(event, index, filteredTabs)}
              onClick={(event) => {
                handleSelectScope(tab.scopeKey)
                event.currentTarget.scrollIntoView({ block: 'nearest', inline: 'nearest' })
              }}
              className={cn(
                'flex w-full cursor-pointer items-center gap-2.5 rounded-lg border-l-[3px] border-l-transparent px-2.5 py-2 text-left transition-colors',
                'focus-visible:ring-ring focus-visible:ring-2 focus-visible:outline-none',
                selected
                  ? 'border-l-primary bg-[var(--list-selected-bg,hsl(var(--accent)))] text-[var(--list-selected-ink,hsl(var(--accent-foreground)))]'
                  : 'hover:bg-[var(--list-hover-bg,hsl(var(--muted)/0.6))] text-foreground'
              )}
            >
              <span aria-hidden="true" className="shrink-0">
                <ConversationAvatar
                  name={tab.label}
                  bot={tab.scopeKey === ALL_SCOPES || tab.scopeKey === SHARED_SCOPE}
                />
              </span>
              <span className="min-w-0 flex-1">
                <span className="flex items-center gap-1.5">
                  <span className="min-w-0 flex-1 truncate text-xs font-semibold">
                    {tab.label}
                  </span>
                  {tab.state !== 'idle' && (
                    <StatusLight status={stateLight(tab.state, false)} decorative />
                  )}
                  {tab.lastTime && (
                    <span className="text-muted-foreground shrink-0 text-[10px] tabular-nums">
                      {formatCompactTime(tab.lastTime)}
                    </span>
                  )}
                </span>
                <span className="mt-0.5 flex items-center gap-1.5">
                  <span className="text-muted-foreground min-w-0 flex-1 truncate text-[11px]">
                    {tab.preview || t('chat.agent.noEvents')}
                  </span>
                  {tab.pendingPermCount > 0 && (
                    <Badge
                      variant="destructive"
                      className="shrink-0 px-1 py-0 text-[10px] tabular-nums"
                    >
                      {tab.pendingPermCount}
                    </Badge>
                  )}
                  {tab.queuedCount > 0 && (
                    <Badge
                      variant="secondary"
                      className="shrink-0 px-1.5 py-0 text-[10px] tabular-nums"
                    >
                      {tab.queuedCount}
                    </Badge>
                  )}
                </span>
              </span>
            </button>
          )
        })}
        {filteredTabs.length <= 1 && sessionQuery.trim() && (
          <p className="text-muted-foreground px-3 py-4 text-center text-xs">
            {t('chat.agent.noMatchingSessions')}
          </p>
        )}
      </div>
    </>
  )

  const sidebarClass = cn(
    'flex min-h-0 shrink-0 flex-col overflow-hidden',
    mobileListOpen ? 'flex w-full md:w-72' : 'hidden md:flex md:w-72',
    !framed && 'border-r'
  )

  if (!framed) {
    return (
      <div
        className="flex h-full min-h-0 overflow-hidden"
        data-agent-workspace-layout="split"
      >
        <aside aria-label={t('chat.agent.sessions')} className={sidebarClass}>
          {sidebarContent}
        </aside>
        {mainPane}
      </div>
    )
  }

  return (
    <div data-chat-workspace="true" data-agent-workspace-layout="split">
      <PageFrame asChild className={sidebarClass}>
        <aside aria-label={t('chat.agent.sessions')}>{sidebarContent}</aside>
      </PageFrame>
      {mainPane}
    </div>
  )
}
