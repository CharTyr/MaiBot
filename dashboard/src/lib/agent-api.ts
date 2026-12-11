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
  context_used?: number
  context_size?: number
}

export type AgentPermissionPolicy = 'approval_required' | 'auto_accept_edits' | 'full_access'

export type AgentPermissionDecision =
  | 'allow_once'
  | 'allow_always'
  | 'reject_once'
  | 'reject_always'

export interface AgentPendingPermission {
  request_id: string
  scope_key: string
  chat_id: string
  chat_name: string
  session_id: string
  tool_call_id: string
  tool_kind: string
  title: string
  detail: string
  changed_paths: string[]
  paths_unknown: boolean
  within_workspace: boolean | null
  options: Array<{ option_id: string; kind: string; name: string }>
  created_at: number
  waiting_sec: number
}

export interface AgentSessionModeState {
  current_mode_id: string
  available_modes: Array<{
    id: string
    name: string
    description?: string
  }>
}

export interface AgentConfigOption {
  id: string
  name: string
  description?: string
  category?: string
  type: 'select' | 'boolean'
  current_value: string | boolean
  options?: Array<{
    value: string
    name: string
    description?: string
  }>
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
  modes?: AgentSessionModeState | null
  config_options?: AgentConfigOption[]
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
    relay_id?: string
    relay_target?: string
    relay_target_name?: string
    relay_images?: Array<{
      name?: string
      ref?: string
      source?: string
      mime_type?: string
      size?: number
    }>
    relay_files?: Array<{
      file_ref?: string
      name?: string
      mime_type?: string
      size?: number
    }>
    relay_failed_files?: Array<{ ref?: string; error?: string }>
  }>
}

export interface AgentEventsResponse {
  events: AgentEvent[]
  queued: AgentEvent[]
  state: string
  error: string
  pending: boolean
  backend: string
  history_generation?: string
  history_base_index?: number
  history_next_index?: number
  history_reset?: boolean
  session_scope?: 'per_chat' | 'shared'
  permission_policy?: AgentPermissionPolicy
  max_concurrent_turns?: number
  active_turns_count?: number
  legacy_shared_session_present?: boolean
  sessions?: AgentSessionSummary[]
  active_tasks?: AgentTaskSummary[]
  queued_tasks?: AgentTaskSummary[]
  recent_tasks?: AgentTaskSummary[]
  pending_permissions?: AgentPendingPermission[]
}

export type AgentDetectionStatus = 'ready' | 'needs_adapter' | 'not_installed'

export type AgentLaunchMode =
  | 'preset'
  | 'desktop_bridge'
  | 'native_cli'
  | 'native_adapter'
  | 'npx_adapter'
  | 'none'

export interface DetectedLocalAgent {
  id: string
  name: string
  vendor: string
  description: string
  status: AgentDetectionStatus
  launch_mode: AgentLaunchMode
  connection: 'dsh' | 'dsh_desktop' | 'custom'
  acp_command: string
  acp_args: string[]
  desktop_manifest: string
  cli_path: string
  adapter_path: string
  version: string
  auth_ready: boolean | null
  auth_hint: string
  install_command: string
  docs_url: string
  notes: string
}

export interface AgentDetectResponse {
  detected_at: number
  platform: string
  ready_count: number
  installed_count: number
  package_runners: string[]
  agents: DetectedLocalAgent[]
}

const root = '/api/webui/agent'

export const agentApi = {
  detectLocalAgents: (signal?: AbortSignal) =>
    backendApi.get<AgentDetectResponse>(`${root}/detect`, { signal }),
  events: (after: number, signal: AbortSignal, generation?: string) =>
    backendApi.get<AgentEventsResponse>(`${root}/events`, {
      query: generation ? { after, generation } : { after },
      signal,
    }),
  message: (text: string, scopeKey = '', replyToChat = false) =>
    backendApi.post<{
      id: string
      backend: string
      scope_key?: string
      chat_id?: string
      chat_name?: string
      reply_to_chat?: boolean
    }>(`${root}/message`, {
      body: scopeKey
        ? replyToChat
          ? { text, scope_key: scopeKey, reply_to_chat: true }
          : { text, scope_key: scopeKey }
        : { text },
    }),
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
      acknowledged?: boolean
      session_detached?: boolean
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
  respondPermission: (
    requestId: string,
    decision: AgentPermissionDecision,
    optionId = '',
    signal?: AbortSignal
  ) =>
    backendApi.post<{
      resolved: boolean
      request_id: string
      decision: AgentPermissionDecision
      option_id?: string
      scope_key: string
      chat_id: string
      chat_name: string
    }>(`${root}/permissions/respond`, {
      body: optionId
        ? { request_id: requestId, decision, option_id: optionId }
        : { request_id: requestId, decision },
      signal,
    }),
  setSessionMode: (scopeKey: string, modeId: string, signal?: AbortSignal) =>
    backendApi.post<{
      updated: boolean
      scope_key: string
      chat_id: string
      chat_name: string
      session_id: string
      mode_id: string
      config_options?: AgentConfigOption[]
    }>(`${root}/sessions/mode`, {
      body: { scope_key: scopeKey, mode_id: modeId },
      signal,
    }),
  setSessionConfig: (
    scopeKey: string,
    configId: string,
    value: string | boolean,
    signal?: AbortSignal
  ) =>
    backendApi.post<{
      updated: boolean
      scope_key: string
      chat_id: string
      chat_name: string
      session_id: string
      config_id: string
      value: string | boolean
      config_options?: AgentConfigOption[]
      mode_id?: string
    }>(`${root}/sessions/config`, {
      body: { scope_key: scopeKey, config_id: configId, value },
      signal,
    }),
}

export type AgentApi = typeof agentApi

export function isDetectedAgentActive(
  agent: DetectedLocalAgent,
  parentValues?: Record<string, unknown>
): boolean {
  if (agent.status !== 'ready') return false
  const currentConnection = String(parentValues?.connection ?? 'dsh')
  if (currentConnection !== agent.connection) return false

  if (agent.connection === 'dsh_desktop') {
    const currentManifest = String(parentValues?.desktop_manifest ?? '').trim()
    return currentManifest === agent.desktop_manifest
  }

  const currentCommand = String(parentValues?.acp_command ?? '').trim()
  if (agent.connection === 'dsh') {
    return (
      currentCommand === agent.acp_command ||
      (agent.acp_command === 'dsh' && (currentCommand === '' || currentCommand === 'dsh'))
    )
  }

  const rawArgs = parentValues?.acp_args
  const currentArgs = Array.isArray(rawArgs) ? rawArgs.map((item) => String(item)) : []
  return (
    currentCommand === agent.acp_command &&
    currentArgs.length === agent.acp_args.length &&
    currentArgs.every((arg, index) => arg === agent.acp_args[index])
  )
}
