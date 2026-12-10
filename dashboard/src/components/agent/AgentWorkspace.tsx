import {
  BrainCircuit,
  Check,
  ChevronRight,
  Circle,
  CircleAlert,
  Clock3,
  ListChecks,
  Loader2,
  MessageSquare,
  Pause,
  Play,
  RotateCcw,
  Send,
  ShieldAlert,
  SlidersHorizontal,
  Square,
  Wrench,
} from 'lucide-react'
import { type KeyboardEvent, useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'

import { Alert, AlertDescription } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { StatusLight, type LightStatus } from '@/components/ui/status-light'
import { PageFrame } from '@/components/ui/surface'
import {
  type AgentApi,
  type AgentEvent,
  type AgentPendingPermission,
  type AgentPermissionDecision,
  type AgentPlanEntry,
  type AgentSessionSummary,
  type AgentTaskSummary,
} from '@/lib/agent-api'
import { cn } from '@/lib/utils'

const ALL_SCOPES = '__all__'
const SHARED_SCOPE = '__shared__'
const DIRECT_SCOPE = '__direct__'

function itemText(item: AgentEvent['items'][number]) {
  return [
    ...(item.summary_parts ?? []),
    ...(item.text_parts ?? []),
    ...(item.parts ?? []).filter((part) => part.type === 'text').map((part) => part.text),
  ]
    .filter(Boolean)
    .join('\n')
}

function mergeTextEvents(events: AgentEvent[]): AgentEvent[] {
  const merged: AgentEvent[] = []
  for (const event of events) {
    const item = event.items[0]
    const previous = merged[merged.length - 1]
    const previousItem = previous?.items[0]
    // ACP 的连续文本事件是流式增量，直接拼接；用户输入、工具、会话切换和消息类型切换都会分段。
    if (
      event.kind === 'step' &&
      event.items.length === 1 &&
      (item.item_type === 'ReasoningItem' || item.item_type === 'AssistantMessageItem') &&
      (item.parts ?? []).every((part) => part.type === 'text') &&
      previous?.kind === 'step' &&
      previous.items.length === 1 &&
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
  if (seconds < 60) return `${Math.round(seconds)}s`
  const mins = Math.floor(seconds / 60)
  const rem = Math.round(seconds % 60)
  return `${mins}m${rem}s`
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
            <Circle aria-hidden="true" className="text-muted-foreground/60 mt-0.5 size-3.5 shrink-0" />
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

function HistoryItem({ item }: { item: AgentEvent['items'][number] }) {
  const { t } = useTranslation()
  if (item.display_kind === 'plan' && item.plan_entries?.length) {
    const completed = item.plan_entries.filter((entry) => entry.status === 'completed').length
    return (
      <details open className="group bg-muted/20 rounded-lg border text-sm">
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
    return (
      <details
        className={cn(
          'group bg-muted/20 rounded-lg border text-sm',
          failed && 'border-destructive/30 bg-destructive/5'
        )}
      >
        <summary className="flex cursor-pointer list-none items-center gap-2 px-3 py-2">
          {item.tool_call ? (
            <Wrench aria-hidden="true" className="text-muted-foreground size-3.5" />
          ) : failed ? (
            <CircleAlert aria-hidden="true" className="text-destructive size-3.5" />
          ) : (
            <Check aria-hidden="true" className="text-muted-foreground size-3.5" />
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
        <pre className="max-h-80 overflow-auto border-t px-3 py-2 text-xs leading-relaxed break-words whitespace-pre-wrap">
          {item.tool_call ? JSON.stringify(item.tool_call.args, null, 2) : item.output}
        </pre>
      </details>
    )
  }
  const text = itemText(item)
  if (!text) return null
  if (item.item_type === 'ReasoningItem') {
    // 思考默认折叠，只露出一行预览；展开后完整显示，避免长推理把回复挤到屏幕外。
    const preview = text.split('\n').find((line) => line.trim()) ?? ''
    return (
      <details data-agent-thought="true" className="group bg-muted/20 rounded-lg border text-sm">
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
  return <div className="text-sm leading-7 break-words whitespace-pre-wrap">{text}</div>
}

function stateLight(state: string, failed: boolean): LightStatus {
  if (failed) return 'error'
  if (state === 'thinking' || state === 'tool') return 'mixed'
  if (state === 'paused') return 'off'
  return state === 'idle' ? 'off' : 'on'
}

function AgentHistory({
  submitted,
  api,
  selectedScope,
  onSelectScope,
}: {
  submitted: AgentEvent[]
  api: AgentApi
  selectedScope: string
  onSelectScope: (scopeKey: string) => void
}) {
  const { t } = useTranslation()
  const [events, setEvents] = useState<AgentEvent[]>([])
  const [queued, setQueued] = useState<AgentEvent[]>([])
  const [sessions, setSessions] = useState<AgentSessionSummary[]>([])
  const [activeTasks, setActiveTasks] = useState<AgentTaskSummary[]>([])
  const [queuedTasks, setQueuedTasks] = useState<AgentTaskSummary[]>([])
  const [pendingPermissions, setPendingPermissions] = useState<AgentPendingPermission[]>([])
  const [sessionScope, setSessionScope] = useState<'per_chat' | 'shared'>('per_chat')
  const [maxConcurrent, setMaxConcurrent] = useState(1)
  const [activeTurnsCount, setActiveTurnsCount] = useState(0)
  const [error, setError] = useState('')
  const [state, setState] = useState('idle')
  const [pending, setPending] = useState(false)
  const [actionBusy, setActionBusy] = useState(false)
  const scroll = useRef<HTMLDivElement>(null)
  const follow = useRef(true)
  const tabRefs = useRef<Record<string, HTMLButtonElement | null>>({})

  useEffect(() => {
    if (follow.current && scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight
  }, [events, queued, submitted, pending, selectedScope])

  useEffect(() => {
    const abort = new AbortController()
    let after = 0
    let timer: ReturnType<typeof setTimeout>
    const tick = async () => {
      try {
        const result = await api.events(after, abort.signal)
        if (!abort.signal.aborted) {
          if (result.events.length) {
            setEvents((current) => [...current, ...result.events])
            after = result.events[result.events.length - 1].index + 1
          }
          setQueued(result.queued)
          setState(result.state)
          setPending(result.pending)
          setError(result.error)
          if (result.sessions) setSessions(result.sessions)
          if (result.active_tasks) setActiveTasks(result.active_tasks)
          if (result.queued_tasks) setQueuedTasks(result.queued_tasks)
          if (result.pending_permissions) setPendingPermissions(result.pending_permissions)
          if (result.session_scope) setSessionScope(result.session_scope)
          if (typeof result.max_concurrent_turns === 'number') {
            setMaxConcurrent(result.max_concurrent_turns)
          }
          if (typeof result.active_turns_count === 'number') {
            setActiveTurnsCount(result.active_turns_count)
          }
        }
      } catch (cause) {
        if (!abort.signal.aborted) setError(String(cause))
      } finally {
        if (!abort.signal.aborted) timer = setTimeout(() => void tick(), 1000)
      }
    }
    void tick()
    return () => {
      abort.abort()
      clearTimeout(timer)
    }
  }, [api])

  const sessionMap = useMemo(() => {
    const map = new Map<string, AgentSessionSummary>()
    for (const session of sessions) {
      map.set(session.scope_key, session)
    }
    return map
  }, [sessions])

  const tabs = useMemo(() => {
    const list: Array<{
      scopeKey: string
      label: string
      state: string
      queuedCount: number
    }> = [
      {
        scopeKey: ALL_SCOPES,
        label: t('chat.agent.allSessions'),
        state: activeTurnsCount > 0 ? state : 'idle',
        queuedCount: queuedTasks.length,
      },
    ]
    for (const session of sessions) {
      list.push({
        scopeKey: session.scope_key,
        label: resolveScopeLabel(session.scope_key, session.chat_name, t),
        state: session.state,
        queuedCount: session.queued_count,
      })
    }
    return list
  }, [sessions, activeTurnsCount, state, queuedTasks.length, t])

  const effectiveScope =
    selectedScope === ALL_SCOPES || sessionMap.has(selectedScope) ? selectedScope : ALL_SCOPES
  const selectedSession = effectiveScope === ALL_SCOPES ? null : (sessionMap.get(effectiveScope) ?? null)

  const handleTabKeyDown = (event: KeyboardEvent<HTMLButtonElement>, currentIndex: number) => {
    let nextIndex = -1
    if (event.key === 'ArrowRight') nextIndex = (currentIndex + 1) % tabs.length
    else if (event.key === 'ArrowLeft') nextIndex = (currentIndex - 1 + tabs.length) % tabs.length
    else if (event.key === 'Home') nextIndex = 0
    else if (event.key === 'End') nextIndex = tabs.length - 1
    if (nextIndex < 0) return
    event.preventDefault()
    const nextTab = tabs[nextIndex]
    onSelectScope(nextTab.scopeKey)
    const button = tabRefs.current[nextTab.scopeKey]
    button?.focus()
    button?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }

  const committed = new Set(events.map((event) => event.id))
  const combinedEvents = useMemo(
    () =>
      mergeTextEvents(
        [
          ...new Map(
            [...submitted, ...queued, ...events].map((event) => [event.id, event] as const)
          ).values(),
        ].sort((a, b) => Date.parse(a.time) - Date.parse(b.time))
      ),
    [submitted, queued, events]
  )

  const visible = useMemo(() => {
    if (effectiveScope === ALL_SCOPES) return combinedEvents
    return combinedEvents.filter((event) => {
      if (event.scope_key) return event.scope_key === effectiveScope
      if (event.chat_id) return event.chat_id === effectiveScope
      return effectiveScope === DIRECT_SCOPE || effectiveScope === SHARED_SCOPE
    })
  }, [combinedEvents, effectiveScope])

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

  const handleTogglePause = async (operation: 'pause' | 'resume') => {
    setActionBusy(true)
    try {
      const controller = new AbortController()
      const result =
        operation === 'resume'
          ? await api.resume(controller.signal)
          : await api.pause(controller.signal)
      setState(operation === 'pause' ? 'paused' : result.agent_state)
      setError(result.error)
    } catch (cause) {
      setError(String(cause))
    } finally {
      setActionBusy(false)
    }
  }

  const handleCancelTask = async (taskId: string, scopeKey?: string) => {
    setActionBusy(true)
    try {
      await api.cancel({ taskId, scopeKey })
      setError('')
    } catch (cause) {
      setError(String(cause))
    } finally {
      setActionBusy(false)
    }
  }

  const handleResetSession = async (scopeKey: string) => {
    setActionBusy(true)
    try {
      await api.resetSession(scopeKey)
      setError('')
      if (effectiveScope === scopeKey) {
        onSelectScope(ALL_SCOPES)
      }
    } catch (cause) {
      setError(String(cause))
    } finally {
      setActionBusy(false)
    }
  }

  const handleRespondPermission = async (
    requestId: string,
    decision: AgentPermissionDecision
  ) => {
    setActionBusy(true)
    try {
      await api.respondPermission(requestId, decision)
      setPendingPermissions((current) =>
        current.filter((item) => item.request_id !== requestId)
      )
      setError('')
    } catch (cause) {
      setError(String(cause))
    } finally {
      setActionBusy(false)
    }
  }

  const handleChangeSessionMode = async (scopeKey: string, modeId: string) => {
    setActionBusy(true)
    try {
      await api.setSessionMode(scopeKey, modeId)
      setSessions((current) =>
        current.map((session) =>
          session.scope_key === scopeKey && session.modes
            ? { ...session, modes: { ...session.modes, current_mode_id: modeId } }
            : session
        )
      )
      setError('')
    } catch (cause) {
      setError(String(cause))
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
      setSessions((current) =>
        current.map((session) => {
          if (session.scope_key !== scopeKey) return session
          if (result.config_options && result.config_options.length > 0) {
            return { ...session, config_options: result.config_options }
          }
          return {
            ...session,
            config_options: (session.config_options ?? []).map((opt) =>
              opt.id === configId ? { ...opt, current_value: value } : opt
            ),
          }
        })
      )
      setError('')
    } catch (cause) {
      setError(String(cause))
    } finally {
      setActionBusy(false)
    }
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div
        role="status"
        className="bg-muted/10 text-muted-foreground flex flex-wrap items-center gap-2 border-b px-5 py-2.5 text-xs"
      >
        <StatusLight status={stateLight(state, Boolean(error))} decorative />
        <span>{t(`chat.agent.${state}`)}</span>
        <Badge variant="outline">ACP</Badge>
        <Badge variant="secondary">
          {sessionScope === 'per_chat'
            ? t('chat.agent.scopePerChat')
            : t('chat.agent.scopeShared')}
        </Badge>
        {(maxConcurrent > 1 || activeTurnsCount > 0) && (
          <Badge variant="outline" className="tabular-nums">
            {t('chat.agent.concurrencyBadge', {
              active: activeTurnsCount,
              max: maxConcurrent,
            })}
          </Badge>
        )}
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
        <span className="ml-auto tabular-nums">
          {t('chat.agent.eventCount', { count: visible.length })}
        </span>
      </div>

      {sessions.length > 0 && (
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
                onKeyDown={(event) => handleTabKeyDown(event, index)}
                onClick={(event) => {
                  onSelectScope(tab.scopeKey)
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

      {selectedSession &&
        ((selectedSession.modes && selectedSession.modes.available_modes.length > 1) ||
          (selectedSession.config_options && selectedSession.config_options.length > 0)) && (
          <div
            role="region"
            aria-label={t('chat.agent.sessionControls')}
            className="bg-muted/5 flex flex-wrap items-center gap-3 border-b px-5 py-2 text-xs"
          >
            <SlidersHorizontal
              aria-hidden="true"
              className="text-muted-foreground size-3.5 shrink-0"
            />
            {selectedSession.modes && selectedSession.modes.available_modes.length > 1 && (
              <label className="flex items-center gap-1.5">
                <span className="text-muted-foreground">{t('chat.agent.sessionMode')}</span>
                <select
                  aria-label={t('chat.agent.sessionMode')}
                  disabled={actionBusy}
                  value={selectedSession.modes.current_mode_id}
                  onChange={(event) =>
                    void handleChangeSessionMode(selectedSession.scope_key, event.target.value)
                  }
                  className="bg-background border-input h-7 rounded-md border px-2 text-xs"
                >
                  {selectedSession.modes.available_modes.map((mode) => (
                    <option key={mode.id} value={mode.id}>
                      {mode.name}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {(selectedSession.config_options ?? []).map((option) =>
              option.type === 'boolean' ? (
                <Button
                  key={option.id}
                  type="button"
                  size="sm"
                  variant={option.current_value ? 'default' : 'outline'}
                  disabled={actionBusy}
                  aria-pressed={Boolean(option.current_value)}
                  onClick={() =>
                    void handleChangeSessionConfig(
                      selectedSession.scope_key,
                      option.id,
                      !option.current_value
                    )
                  }
                >
                  {option.name}
                </Button>
              ) : (
                option.options &&
                option.options.length > 0 && (
                  <label key={option.id} className="flex items-center gap-1.5">
                    <span className="text-muted-foreground">{option.name}</span>
                    <select
                      aria-label={option.name}
                      disabled={actionBusy}
                      value={String(option.current_value)}
                      onChange={(event) =>
                        void handleChangeSessionConfig(
                          selectedSession.scope_key,
                          option.id,
                          event.target.value
                        )
                      }
                      className="bg-background border-input h-7 rounded-md border px-2 text-xs"
                    >
                      {option.options.map((choice) => (
                        <option key={choice.value} value={choice.value}>
                          {choice.name}
                        </option>
                      ))}
                    </select>
                  </label>
                )
              )
            )}
          </div>
        )}

      {showLivePanel && (
        <div className="bg-muted/10 space-y-2 border-b px-5 py-3">
          {scopedPermissions.length > 0 && (
            <div
              role="region"
              aria-label={t('chat.agent.permissionRequests')}
              className="space-y-2"
            >
              {scopedPermissions.map((perm) => {
                const label = resolveScopeLabel(perm.scope_key, perm.chat_name, t)
                return (
                  <div
                    key={perm.request_id}
                    data-agent-permission={perm.request_id}
                    className="rounded-lg border border-amber-500/40 bg-amber-500/5 px-3 py-2.5 text-xs"
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <ShieldAlert
                        aria-hidden="true"
                        className="size-4 shrink-0 text-amber-500"
                      />
                      <span className="font-medium">{t('chat.agent.permissionTitle')}</span>
                      <Badge variant="outline">{label}</Badge>
                      <Badge variant="secondary" className="font-mono text-[11px]">
                        {perm.tool_kind}
                      </Badge>
                      {(perm.within_workspace === false || perm.paths_unknown) && (
                        <Badge variant="destructive" className="text-[11px]">
                          {t('chat.agent.outsideWorkspace')}
                        </Badge>
                      )}
                      <span className="min-w-0 flex-1 truncate font-medium">{perm.title}</span>
                    </div>
                    {perm.detail && (
                      <p className="text-muted-foreground mt-1.5 break-all font-mono text-[11px]">
                        {perm.detail}
                      </p>
                    )}
                    {perm.changed_paths.length > 0 && (
                      <p className="text-muted-foreground mt-1 truncate font-mono text-[11px]">
                        {perm.changed_paths.slice(0, 4).join(', ')}
                        {perm.changed_paths.length > 4
                          ? ` (+${perm.changed_paths.length - 4})`
                          : ''}
                      </p>
                    )}
                    <div className="mt-2 flex flex-wrap items-center gap-2">
                      <Button
                        type="button"
                        size="sm"
                        disabled={actionBusy}
                        onClick={() =>
                          void handleRespondPermission(perm.request_id, 'allow_once')
                        }
                      >
                        {t('chat.agent.allowOnce')}
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        disabled={actionBusy}
                        onClick={() =>
                          void handleRespondPermission(perm.request_id, 'allow_always')
                        }
                      >
                        {t('chat.agent.allowAlways')}
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        disabled={actionBusy}
                        onClick={() =>
                          void handleRespondPermission(perm.request_id, 'reject_once')
                        }
                      >
                        {t('chat.agent.rejectOnce')}
                      </Button>
                    </div>
                  </div>
                )
              })}
            </div>
          )}

          {scopedActiveTasks.length > 0 && (
            <ul className="space-y-1.5">
              {scopedActiveTasks.map((task) => {
                const label = resolveScopeLabel(task.scope_key, task.chat_name, t)
                const taskSession = sessions.find((item) => item.scope_key === task.scope_key)
                const liveThought = taskSession?.last_thought?.trim()
                const totalTokens = taskSession?.usage?.total_tokens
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
                    <span className="min-w-0 flex-1 truncate">{task.summary || t('chat.agent.running')}</span>
                    {task.active_tool && (
                      <Badge variant="secondary" className="max-w-40 truncate font-mono text-[11px]">
                        <Wrench aria-hidden="true" className="mr-1 size-3 shrink-0" />
                        {task.active_tool}
                      </Badge>
                    )}
                    {typeof totalTokens === 'number' && totalTokens > 0 && (
                      <Badge variant="outline" className="shrink-0 tabular-nums text-[11px]">
                        {t('chat.agent.tokensBadge', { count: totalTokens.toLocaleString() })}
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

      <div
        ref={scroll}
        className="min-h-0 flex-1 overflow-y-auto px-4 py-6 md:px-8"
        onScroll={(event) => {
          const element = event.currentTarget
          follow.current = element.scrollHeight - element.scrollTop - element.clientHeight < 80
        }}
      >
        <div className="mx-auto max-w-4xl">
          {error && (
            <Alert variant="destructive" className="mb-4">
              <CircleAlert aria-hidden="true" className="size-4" />
              <AlertDescription className="break-words">{error}</AlertDescription>
            </Alert>
          )}
          {!visible.length && !error && (
            <div className="text-muted-foreground flex min-h-60 flex-col items-center justify-center gap-3">
              <BrainCircuit aria-hidden="true" className="size-8 opacity-40" />
              <p className="text-sm">{t('chat.agent.noEvents')}</p>
            </div>
          )}
          {visible.map((event) => {
            const input = event.kind === 'user'
            const Icon = input ? MessageSquare : BrainCircuit
            const eventScopeLabel =
              effectiveScope === ALL_SCOPES && (event.chat_name || event.scope_key)
                ? resolveScopeLabel(event.scope_key ?? '', event.chat_name, t)
                : ''
            return (
              <article
                key={event.id}
                className="border-border/70 relative border-l pb-7 pl-6 last:border-transparent"
              >
                <span
                  aria-hidden="true"
                  className={cn(
                    'bg-background absolute top-0 -left-3 flex size-6 items-center justify-center rounded-full border',
                    input && 'text-primary'
                  )}
                >
                  <Icon className="size-3" />
                </span>
                <header className="text-muted-foreground mb-2 flex items-center gap-2 pt-0.5 text-xs">
                  <span className={cn('font-medium', input ? 'text-primary' : 'text-foreground')}>
                    {t(
                      input
                        ? 'chat.agent.userMessage'
                        : event.kind === 'system'
                          ? 'chat.agent.systemEvent'
                          : 'chat.agent.stepEvent'
                    )}
                  </span>
                  {eventScopeLabel && (
                    <Badge variant="outline" className="max-w-40 truncate py-0 text-[11px]">
                      {eventScopeLabel}
                    </Badge>
                  )}
                  {input && !committed.has(event.id) && (
                    <span className="bg-muted rounded-full px-2 py-0.5">
                      {t('chat.agent.queued')}
                    </span>
                  )}
                  <time
                    dateTime={event.time}
                    className="ml-auto flex items-center gap-1 tabular-nums"
                  >
                    <Clock3 aria-hidden="true" className="size-3" />
                    {new Date(event.time).toLocaleString()}
                  </time>
                </header>
                <div
                  className={cn(
                    'space-y-2',
                    input && 'border-primary/15 bg-primary/5 rounded-xl border px-4 py-3'
                  )}
                >
                  {event.items.map((item, index) => (
                    <HistoryItem key={index} item={item} />
                  ))}
                </div>
              </article>
            )
          })}
          {pending && state !== 'paused' && (
            <div className="text-muted-foreground flex items-center gap-2 pl-6 text-sm">
              <span aria-hidden="true" className="bg-primary size-1.5 animate-pulse rounded-full" />
              {t('chat.agent.running')}
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

export function AgentWorkspace({ api, titleKey }: { api: AgentApi; titleKey: string }) {
  const { t } = useTranslation()
  const messageKey = 'chat.agent.message'
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [submitted, setSubmitted] = useState<AgentEvent[]>([])
  const [selectedScope, setSelectedScope] = useState(ALL_SCOPES)

  const targetScopeForSend =
    selectedScope === ALL_SCOPES || selectedScope === SHARED_SCOPE || selectedScope === DIRECT_SCOPE
      ? ''
      : selectedScope

  return (
    <PageFrame className="flex h-full min-h-0 flex-col">
      <header className="flex flex-wrap items-center gap-2 border-b p-4">
        <h1 className="mr-auto font-semibold">{t(titleKey)}</h1>
      </header>
      <AgentHistory
        submitted={submitted}
        api={api}
        selectedScope={selectedScope}
        onSelectScope={setSelectedScope}
      />
      <form
        className="flex gap-2 border-t p-4"
        onSubmit={async (event) => {
          event.preventDefault()
          if (!text.trim() || busy) return
          setBusy(true)
          setError('')
          try {
            const sent = await api.message(text, targetScopeForSend)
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
            setText('')
          } catch (cause) {
            setError(String(cause))
          } finally {
            setBusy(false)
          }
        }}
      >
        <Input
          value={text}
          onChange={(event) => setText(event.target.value)}
          disabled={busy}
          placeholder={t(messageKey)}
          aria-label={t(messageKey)}
        />
        <Button type="submit" disabled={busy || !text.trim()}>
          <Send aria-hidden="true" className="mr-1.5 size-4" />
          {t('chat.agent.send')}
        </Button>
      </form>
      {error && (
        <p role="alert" className="text-destructive px-4 pb-3 text-sm">
          {error}
        </p>
      )}
    </PageFrame>
  )
}
