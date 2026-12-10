import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { type AgentApi, type AgentEventsResponse } from '@/lib/agent-api'

import { AgentWorkspace } from '../AgentWorkspace'

vi.mock('react-i18next', () => {
  const t = (key: string, opts?: Record<string, unknown>) => {
    if (opts && 'active' in opts && 'max' in opts) {
      return `${key} ${String(opts.active)}/${String(opts.max)}`
    }
    if (opts && 'count' in opts) {
      return `${key} ${String(opts.count)}`
    }
    return key
  }
  return {
    useTranslation: () => ({ t, i18n: { language: 'zh-CN' } }),
  }
})

function buildSnapshot(): AgentEventsResponse {
  return {
    events: [
      {
        index: 0,
        id: 'ev-a',
        time: '2026-12-09T10:00:00+08:00',
        kind: 'step',
        scope_key: 'chat_a',
        chat_id: 'chat_a',
        chat_name: '群聊 Alpha',
        items: [
          {
            item_type: 'AssistantMessageItem',
            parts: [{ type: 'text', text: '### Alpha 调研进度\n\n- **核心结论**：`verified`' }],
          },
        ],
      },
      {
        index: 1,
        id: 'ev-b',
        time: '2026-12-09T10:01:00+08:00',
        kind: 'step',
        scope_key: 'chat_b',
        chat_id: 'chat_b',
        chat_name: '私聊 Beta',
        items: [
          {
            item_type: 'ProviderActivityItem',
            display_kind: 'plan',
            plan_entries: [
              { content: '拉取资料', status: 'completed' },
              { content: '生成结论', status: 'in_progress' },
            ],
          },
        ],
      },
    ],
    queued: [],
    state: 'tool',
    error: '',
    pending: true,
    backend: 'acp',
    session_scope: 'per_chat',
    max_concurrent_turns: 2,
    active_turns_count: 1,
    sessions: [
      {
        scope_key: 'chat_a',
        chat_id: 'chat_a',
        chat_name: '群聊 Alpha',
        external_session_id: 'ext-1',
        state: 'tool',
        active_task_ids: ['task-a'],
        queued_count: 0,
        started_at: 1000,
        elapsed_sec: 12.4,
        last_activity_at: 1012,
        active_tool: 'web_fetch',
        last_tool: 'web_fetch',
        plan: [
          { content: '检索来源', status: 'completed' },
          { content: '交叉核对', status: 'in_progress' },
        ],
        last_thought: '正在对比两篇论文的实验口径',
        usage: { total_tokens: 4200, input_tokens: 3000, output_tokens: 1200 },
        modes: {
          current_mode_id: 'code',
          available_modes: [
            { id: 'code', name: '编码模式' },
            { id: 'plan', name: '规划模式' },
          ],
        },
        config_options: [
          {
            id: 'thought_level',
            name: '思考深度',
            category: 'thought_level',
            type: 'select',
            current_value: 'low',
            options: [
              { value: 'low', name: '低' },
              { value: 'high', name: '高' },
            ],
          },
          {
            id: 'fast_mode',
            name: '快速模式',
            type: 'boolean',
            current_value: false,
          },
        ],
        stop_reason: null,
        last_error: '',
      },
      {
        scope_key: 'chat_b',
        chat_id: 'chat_b',
        chat_name: '私聊 Beta',
        external_session_id: 'ext-2',
        state: 'idle',
        active_task_ids: [],
        queued_count: 1,
        started_at: null,
        elapsed_sec: null,
        last_activity_at: 990,
        active_tool: null,
        last_tool: null,
        plan: [],
        stop_reason: 'end_turn',
        last_error: '',
      },
    ],
    active_tasks: [
      {
        task_id: 'task-a',
        scope_key: 'chat_a',
        chat_id: 'chat_a',
        chat_name: '群聊 Alpha',
        summary: '查一下最新论文结论',
        status: 'running',
        created_at: 999,
        started_at: 1000,
        finished_at: null,
        elapsed_sec: 12.4,
        external_session_id: 'ext-1',
        active_tool: 'web_fetch',
        last_tool: 'web_fetch',
        tool_calls_count: 1,
        error: '',
      },
    ],
    queued_tasks: [],
    recent_tasks: [],
    pending_permissions: [
      {
        request_id: 'perm-1',
        scope_key: 'chat_a',
        chat_id: 'chat_a',
        chat_name: '群聊 Alpha',
        session_id: 'ext-1',
        tool_call_id: 'tc-1',
        tool_kind: 'edit',
        title: '修改 /etc/hosts',
        detail: '/etc/hosts',
        changed_paths: ['/etc/hosts'],
        paths_unknown: false,
        within_workspace: false,
        options: [
          { option_id: 'opt-allow', kind: 'allow_once', name: 'Allow once' },
          { option_id: 'opt-always', kind: 'allow_always', name: 'Always' },
          { option_id: 'opt-deny', kind: 'reject_once', name: 'Deny' },
        ],
        created_at: 1005,
        waiting_sec: 3.2,
      },
    ],
  }
}

function makeMockApi(): AgentApi {
  const snapshot = buildSnapshot()
  return {
    events: vi.fn().mockResolvedValue(snapshot),
    message: vi.fn().mockResolvedValue({
      id: 'new-msg',
      backend: 'acp',
      scope_key: 'chat_a',
      chat_id: 'chat_a',
      chat_name: '群聊 Alpha',
    }),
    resume: vi.fn().mockResolvedValue({ agent_state: 'idle', error: '' }),
    pause: vi.fn().mockResolvedValue({ agent_state: 'paused', error: '' }),
    cancel: vi.fn().mockResolvedValue({
      cancelled: true,
      stage: 'running',
      task_id: 'task-a',
      scope_key: 'chat_a',
      chat_id: 'chat_a',
      chat_name: '群聊 Alpha',
    }),
    resetSession: vi.fn().mockResolvedValue({
      reset: true,
      scope_key: 'chat_a',
      chat_id: 'chat_a',
      chat_name: '群聊 Alpha',
      previous_session_id: 'ext-1',
    }),
    respondPermission: vi.fn().mockResolvedValue({
      resolved: true,
      request_id: 'perm-1',
      decision: 'allow_once',
      scope_key: 'chat_a',
      chat_id: 'chat_a',
      chat_name: '群聊 Alpha',
    }),
    setSessionMode: vi.fn().mockResolvedValue({
      updated: true,
      scope_key: 'chat_a',
      chat_id: 'chat_a',
      chat_name: '群聊 Alpha',
      session_id: 'ext-1',
      mode_id: 'plan',
    }),
    setSessionConfig: vi.fn().mockResolvedValue({
      updated: true,
      scope_key: 'chat_a',
      chat_id: 'chat_a',
      chat_name: '群聊 Alpha',
      session_id: 'ext-1',
      config_id: 'thought_level',
      value: 'high',
      config_options: [],
    }),
  }
}

afterEach(() => {
  vi.clearAllMocks()
})

describe('AgentWorkspace', () => {
  it('renders multi-session tabs with real chat names, live plan, and supports cancel & reset', async () => {
    const api = makeMockApi()
    render(<AgentWorkspace api={api} titleKey="sidebar.menu.agent" />)

    // 显示真实聊天名称与并发徽标，不暴露裸 session_id
    await waitFor(() => {
      expect(screen.getByRole('tab', { name: /群聊 Alpha/ })).toBeInTheDocument()
    })
    expect(screen.getByRole('tab', { name: /私聊 Beta/ })).toBeInTheDocument()
    expect(screen.getByText('chat.agent.concurrencyBadge 1/2')).toBeInTheDocument()
    expect(screen.getByText('检索来源')).toBeInTheDocument()
    expect(screen.getByText('交叉核对')).toBeInTheDocument()
    expect(screen.getByText('web_fetch')).toBeInTheDocument()
    expect(screen.getByText('正在对比两篇论文的实验口径')).toBeInTheDocument()
    expect(screen.getByText('chat.agent.tokensBadge 4,200')).toBeInTheDocument()

    // 取消运行中的单任务
    const cancelButton = screen.getByRole('button', { name: 'chat.agent.cancelTask 群聊 Alpha' })
    fireEvent.click(cancelButton)
    await waitFor(() => {
      expect(api.cancel).toHaveBeenCalledWith({ taskId: 'task-a', scopeKey: 'chat_a' })
    })

    // 通过键盘方向键切换到第一个真实会话 Tab，应过滤事件并显示重置会话按钮
    const allTab = screen.getByRole('tab', { name: 'chat.agent.allSessions' })
    fireEvent.keyDown(allTab, { key: 'ArrowRight' })
    const alphaTab = screen.getByRole('tab', { name: /群聊 Alpha/ })
    expect(alphaTab).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('heading', { name: 'Alpha 调研进度' })).toBeInTheDocument()
    expect(screen.getByText('核心结论').tagName).toBe('STRONG')
    expect(screen.getByText('verified').tagName).toBe('CODE')
    expect(screen.queryByText('拉取资料')).not.toBeInTheDocument()

    // 校验实时权限审批卡片（含超出工作区警示）与审批按钮
    expect(screen.getByText('修改 /etc/hosts')).toBeInTheDocument()
    expect(screen.getByText('chat.agent.outsideWorkspace')).toBeInTheDocument()
    const allowOnceBtn = screen.getByRole('button', { name: 'chat.agent.allowOnce' })
    fireEvent.click(allowOnceBtn)
    await waitFor(() => {
      expect(api.respondPermission).toHaveBeenCalledWith('perm-1', 'allow_once')
    })

    // 校验动态会话模式与配置项控件
    const modeSelect = screen.getByLabelText('chat.agent.sessionMode')
    fireEvent.change(modeSelect, { target: { value: 'plan' } })
    await waitFor(() => {
      expect(api.setSessionMode).toHaveBeenCalledWith('chat_a', 'plan')
    })

    const thoughtSelect = screen.getByLabelText('思考深度')
    fireEvent.change(thoughtSelect, { target: { value: 'high' } })
    await waitFor(() => {
      expect(api.setSessionConfig).toHaveBeenCalledWith('chat_a', 'thought_level', 'high')
    })

    const fastToggle = screen.getByRole('button', { name: '快速模式' })
    fireEvent.click(fastToggle)
    await waitFor(() => {
      expect(api.setSessionConfig).toHaveBeenCalledWith('chat_a', 'fast_mode', true)
    })

    const resetButton = screen.getByRole('button', { name: 'chat.agent.resetSession 群聊 Alpha' })
    fireEvent.click(resetButton)
    await waitFor(() => {
      expect(api.resetSession).toHaveBeenCalledWith('chat_a')
    })
  })
})
