import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { AgentConnectionSettings } from '@/components/agent/AgentConnectionSettings'
import {
  agentApi,
  isDetectedAgentActive,
  type AgentDetectResponse,
} from '@/lib/agent-api'

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string) => key,
  }),
}))

const SAMPLE_DETECT_RESPONSE: AgentDetectResponse = {
  detected_at: 1700000000,
  platform: 'linux',
  ready_count: 2,
  installed_count: 3,
  package_runners: ['npx'],
  agents: [
    {
      id: 'codex',
      name: 'Codex',
      vendor: 'OpenAI',
      description: 'OpenAI Codex CLI，通过官方 ACP 适配器接入。',
      status: 'ready',
      launch_mode: 'npx_adapter',
      connection: 'custom',
      acp_command: 'npx',
      acp_args: ['-y', '@agentclientprotocol/codex-acp'],
      desktop_manifest: '',
      cli_path: '/usr/local/bin/codex',
      adapter_path: '',
      version: '0.42.0',
      auth_ready: true,
      auth_hint: '已检测到本机配置 ~/.codex/auth.json',
      install_command: 'npm install -g @agentclientprotocol/codex-acp',
      docs_url: '',
      notes: '已检测到本机 codex，将通过 npx 启动官方适配器。',
    },
    {
      id: 'opencode',
      name: 'OpenCode',
      vendor: 'OpenCode',
      description: '开源终端 Coding Agent，原生支持 opencode acp。',
      status: 'ready',
      launch_mode: 'native_cli',
      connection: 'custom',
      acp_command: '/root/.opencode/bin/opencode',
      acp_args: ['acp'],
      desktop_manifest: '',
      cli_path: '/root/.opencode/bin/opencode',
      adapter_path: '',
      version: '1.17.13',
      auth_ready: true,
      auth_hint: '已检测到本机配置 ~/.local/share/opencode/auth.json',
      install_command: 'npm install -g opencode-ai',
      docs_url: '',
      notes: '已检测到本机 opencode，可直接以原生 ACP 模式启动。',
    },
    {
      id: 'claude',
      name: 'Claude Code',
      vendor: 'Anthropic',
      description: 'Anthropic Claude Code CLI',
      status: 'needs_adapter',
      launch_mode: 'none',
      connection: 'custom',
      acp_command: '',
      acp_args: [],
      desktop_manifest: '',
      cli_path: '/usr/local/bin/claude',
      adapter_path: '',
      version: '1.0.5',
      auth_ready: false,
      auth_hint: '未检测到本机登录凭据，首次连接前请先在终端完成登录或配置 API Key',
      install_command: 'npm install -g @agentclientprotocol/claude-agent-acp',
      docs_url: '',
      notes: '缺少 ACP 适配器。',
    },
    {
      id: 'gemini',
      name: 'Gemini CLI',
      vendor: 'Google',
      description: 'Google Gemini CLI，原生支持 --acp 模式。',
      status: 'not_installed',
      launch_mode: 'none',
      connection: 'custom',
      acp_command: '',
      acp_args: [],
      desktop_manifest: '',
      cli_path: '',
      adapter_path: '',
      version: '',
      auth_ready: null,
      auth_hint: '',
      install_command: 'npm install -g @google/gemini-cli',
      docs_url: '',
      notes: '',
    },
  ],
}

describe('AgentConnectionSettings', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('auto-detects local agents and applies Codex ACP fields atomically via onParentChange', async () => {
    const detectSpy = vi
      .spyOn(agentApi, 'detectLocalAgents')
      .mockResolvedValue(SAMPLE_DETECT_RESPONSE)

    let formState: Record<string, unknown> = {
      connection: 'dsh',
      acp_command: 'dsh',
      acp_args: [],
    }
    const changes: Array<[string, unknown]> = []
    const onParentChange = (field: string, value: unknown) => {
      changes.push([field, value])
      formState = { ...formState, [field]: value }
    }

    const { rerender } = render(
      <AgentConnectionSettings
        fieldPath="agent.connection"
        value={formState.connection}
        parentValues={formState}
        onParentChange={onParentChange}
      >
        <div>connection-select</div>
      </AgentConnectionSettings>
    )

    await waitFor(() => {
      expect(screen.getByText('2 项可直接使用')).toBeInTheDocument()
    })
    expect(detectSpy).toHaveBeenCalledTimes(1)
    expect(screen.getByText('v0.42.0')).toBeInTheDocument()
    expect(screen.getByText('v1.17.13')).toBeInTheDocument()
    expect(screen.getByText('缺 ACP 适配器')).toBeInTheDocument()

    // 一键填入 Codex ACP
    const applyCodexBtn = screen.getByRole('button', { name: '一键填入 Codex' })
    fireEvent.click(applyCodexBtn)

    expect(changes).toEqual([
      ['connection', 'custom'],
      ['acp_command', 'npx'],
      ['acp_args', ['-y', '@agentclientprotocol/codex-acp']],
    ])
    expect(screen.getByRole('status')).toHaveTextContent('已填入 Codex')

    // 回填后重新渲染应高亮“当前已选用”且按钮切换为“已应用”
    rerender(
      <AgentConnectionSettings
        fieldPath="agent.connection"
        value={formState.connection}
        parentValues={formState}
        onParentChange={onParentChange}
      >
        <div>connection-select</div>
      </AgentConnectionSettings>
    )
    expect(screen.getByText('当前已选用')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '已应用 Codex' })).toBeDisabled()
    expect(isDetectedAgentActive(SAMPLE_DETECT_RESPONSE.agents[0], formState)).toBe(true)
    expect(isDetectedAgentActive(SAMPLE_DETECT_RESPONSE.agents[1], formState)).toBe(false)
  })

  it('supports copying install commands without disabling the button and recovers from detection errors', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })

    const detectSpy = vi
      .spyOn(agentApi, 'detectLocalAgents')
      .mockRejectedValueOnce(new Error('network down'))
      .mockResolvedValueOnce(SAMPLE_DETECT_RESPONSE)

    render(
      <AgentConnectionSettings
        fieldPath="agent.connection"
        value="dsh"
        parentValues={{ connection: 'dsh', acp_command: 'dsh', acp_args: [] }}
      >
        <div>connection-select</div>
      </AgentConnectionSettings>
    )

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('探测本机 Agent 失败：network down')
    })

    // 点击重试恢复
    fireEvent.click(screen.getByRole('button', { name: '重试' }))
    await waitFor(() => {
      expect(screen.getByText('2 项可直接使用')).toBeInTheDocument()
    })
    expect(detectSpy).toHaveBeenCalledTimes(2)

    // 复制安装命令后按钮保持可点击（不禁用，保留键盘焦点并支持重试）
    const copyBtn = screen.getByRole('button', { name: '复制 Claude Code 安装命令' })
    fireEvent.click(copyBtn)
    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith('npm install -g @agentclientprotocol/claude-agent-acp')
      expect(copyBtn).toHaveAttribute('data-copied', '')
    })
    expect(copyBtn).not.toBeDisabled()
    expect(screen.getByRole('status')).toHaveTextContent('已复制 Claude Code 安装命令')
  })
})
