import { backendApi } from '@/lib/http'

export interface AgentPlanEntry {
  content: string
  status: 'pending' | 'in_progress' | 'completed'
  priority?: string
}

export interface AgentUsageSummary {
  total_tokens?: number
  input_tokens?: number
  output_tokens?: number
  cached_read_tokens?: number
  thought_tokens?: number
}

export interface AgentTaskSummary {
  task_id: string
  scope_key: string
  chat_id: string
  chat_name: string
  summary: string
  status: 'queued' | 'running' | 'completed' | 'failed' | 'cancelled' | 'timed_out'
  created_at: number
  started_at: number | null
  finished_at: number | null
  elapsed_sec: number | null
  external_session_id: string | null
  active_tool: string | null
  last_tool: string | null
  tool_calls_count: number
  error: string
  queue_position?: number
}

export interface AgentSessionSummary {
  scope_key: string
  chat_id: string
  chat_name: string
  external_session_id: string | null
  state: 'idle' | 'thinking' | 'tool'
  active_task_ids: string[]
  queued_count: number
  started_at: number | null
  elapsed_sec: number | null
  last_activity_at: number
  active_tool: string | null
  last_tool: string | null
  plan: AgentPlanEntry[]
  last_thought?: string
  usage?: AgentUsageSummary | null
  stop_reason: string | null
  last_error: string
}

export interface AgentEvent {
  backend?: string
  index: number
  id: string
  time: string
  kind: string
  scope_key?: string
  chat_id?: string
  chat_name?: string
  items: Array<{
    item_type: string
    logical_turn_id?: string | null
    parts?: Array<{ type: string; text?: string }>
    tool_call?: { func_name: string; args: unknown }
    output?: string
    success?: boolean
    tool_name?: string
    display_kind?: string
    summary_parts?: string[]
    text_parts?: string[]
    plan_entries?: AgentPlanEntry[]
  }>
}

export interface AgentEventsResponse {
  events: AgentEvent[]
  queued: AgentEvent[]
  state: string
  error: string
  pending: boolean
  backend: string
  session_scope?: 'per_chat' | 'shared'
  max_concurrent_turns?: number
  active_turns_count?: number
  sessions?: AgentSessionSummary[]
  active_tasks?: AgentTaskSummary[]
  queued_tasks?: AgentTaskSummary[]
  recent_tasks?: AgentTaskSummary[]
}

const root = '/api/webui/agent'

export const agentApi = {
  events: (after: number, signal: AbortSignal) =>
    backendApi.get<AgentEventsResponse>(`${root}/events`, { query: { after }, signal }),
  message: (text: string, scopeKey = '') =>
    backendApi.post<{
      id: string
      backend: string
      scope_key?: string
      chat_id?: string
      chat_name?: string
    }>(`${root}/message`, { body: scopeKey ? { text, scope_key: scopeKey } : { text } }),
  resume: (signal: AbortSignal) =>
    backendApi.post<{ agent_state: string; error: string }>(`${root}/control`, {
      body: { operation: 'resume' },
      signal,
    }),
  pause: (signal: AbortSignal) =>
    backendApi.post<{ agent_state: string; error: string }>(`${root}/control`, {
      body: { operation: 'pause' },
      signal,
    }),
  cancel: (params: { taskId?: string; scopeKey?: string }, signal?: AbortSignal) =>
    backendApi.post<{
      cancelled: boolean
      stage: string
      task_id: string
      scope_key: string
      chat_id: string
      chat_name: string
    }>(`${root}/cancel`, {
      body: {
        task_id: params.taskId ?? '',
        scope_key: params.scopeKey ?? '',
      },
      signal,
    }),
  resetSession: (scopeKey: string, signal?: AbortSignal) =>
    backendApi.post<{
      reset: boolean
      scope_key: string
      chat_id: string
      chat_name: string
      previous_session_id: string | null
    }>(`${root}/sessions/reset`, {
      body: { scope_key: scopeKey },
      signal,
    }),
}

export type AgentApi = typeof agentApi
