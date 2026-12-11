import { useCallback, useEffect, useRef, useState } from 'react'

import { Check, CheckCircle2, Copy, RefreshCw, Terminal } from 'lucide-react'
import { useTranslation } from 'react-i18next'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  agentApi,
  isDetectedAgentActive,
  type AgentDetectResponse,
  type DetectedLocalAgent,
} from '@/lib/agent-api'
import type { FieldHookComponentProps } from '@/lib/field-hooks'
import { cn } from '@/lib/utils'

function formatLaunchPreview(agent: DetectedLocalAgent): string {
  if (agent.connection === 'dsh_desktop') {
    return agent.desktop_manifest || '~/.dsh/maibot-desktop.json'
  }
  if (agent.connection === 'dsh') {
    const cmd = agent.acp_command || 'dsh'
    return `${cmd} --profile acp`
  }
  const parts = [agent.acp_command, ...agent.acp_args].filter(Boolean)
  return parts.join(' ')
}

function legacyCopyText(text: string): boolean {
  const previousFocus =
    document.activeElement instanceof HTMLElement ? document.activeElement : null
  const field = document.createElement('textarea')
  field.value = text
  field.setAttribute('readonly', '')
  field.style.cssText = 'position:fixed;inset-block-start:0;opacity:0;pointer-events:none'
  document.body.append(field)
  field.select()
  try {
    return typeof document.execCommand === 'function' ? document.execCommand('copy') : false
  } catch {
    return false
  } finally {
    field.remove()
    previousFocus?.focus({ preventScroll: true })
  }
}

async function copyTextToClipboard(text: string): Promise<boolean> {
  if (!text) return false
  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text)
      return true
    } catch {
      return legacyCopyText(text)
    }
  }
  return legacyCopyText(text)
}

function statusBadgeMeta(agent: DetectedLocalAgent): {
  label: string
  className: string
} {
  if (agent.status === 'ready') {
    if (agent.launch_mode === 'npx_adapter') {
      return {
        label: '通过 npx/bunx 就绪',
        className: 'border-sky-500/30 bg-sky-500/10 text-sky-700 dark:text-sky-300',
      }
    }
    return {
      label: '已就绪',
      className: 'border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300',
    }
  }
  if (agent.status === 'needs_adapter') {
    return {
      label: '缺 ACP 适配器',
      className: 'border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300',
    }
  }
  return {
    label: '未检测到',
    className: 'border-border bg-muted/50 text-muted-foreground',
  }
}

export function AgentConnectionSettings({
  children,
  parentValues,
  onChange,
  onParentChange,
}: FieldHookComponentProps) {
  const { t } = useTranslation()
  const [detectResult, setDetectResult] = useState<AgentDetectResponse | null>(null)
  const [detecting, setDetecting] = useState(true)
  const [detectError, setDetectError] = useState('')
  const [statusMessage, setStatusMessage] = useState('')
  const [copyStates, setCopyStates] = useState<Record<string, 'copied' | 'failed'>>({})
  const [undetectedExpanded, setUndetectedExpanded] = useState<boolean | null>(null)

  const requestIdRef = useRef(0)
  const abortRef = useRef<AbortController | null>(null)
  const lastAnnouncementRef = useRef('')
  const copyTimersRef = useRef<Record<string, ReturnType<typeof setTimeout>>>({})
  const statusTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  const announceStatus = useCallback((rawMessage: string, autoClearMs = 4000) => {
    if (statusTimerRef.current) {
      clearTimeout(statusTimerRef.current)
      statusTimerRef.current = null
    }
    // VoiceOver skips identical consecutive messages in the same live region; append NBSP on repeat.
    const nextMessage =
      rawMessage === lastAnnouncementRef.current ? `${rawMessage}\u00A0` : rawMessage
    lastAnnouncementRef.current = nextMessage
    setStatusMessage(nextMessage)
    if (autoClearMs > 0) {
      statusTimerRef.current = setTimeout(() => {
        setStatusMessage('')
        statusTimerRef.current = null
      }, autoClearMs)
    }
  }, [])

  const runDetection = useCallback(async (manual = false) => {
    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller
    const reqId = ++requestIdRef.current
    setDetecting(true)
    setDetectError('')
    try {
      const result = await agentApi.detectLocalAgents(controller.signal)
      if (reqId !== requestIdRef.current) return
      if (!result || !Array.isArray(result.agents)) return
      setDetectResult(result)
      if (manual) {
        announceStatus(
          result.ready_count > 0
            ? `已探测到 ${result.ready_count} 个可直接使用的本机 ACP Agent`
            : '探测完成，本机暂未发现可直接启动的 ACP Agent'
        )
      }
    } catch (cause) {
      if (controller.signal.aborted || reqId !== requestIdRef.current) return
      setDetectError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      if (reqId === requestIdRef.current) {
        setDetecting(false)
      }
    }
  }, [announceStatus])

  useEffect(() => {
    const controller = new AbortController()
    abortRef.current = controller
    const reqId = ++requestIdRef.current
    const timers = copyTimersRef.current

    void agentApi
      .detectLocalAgents(controller.signal)
      .then((result) => {
        if (controller.signal.aborted || reqId !== requestIdRef.current) return
        if (!result || !Array.isArray(result.agents)) return
        setDetectResult(result)
        setDetectError('')
      })
      .catch((cause) => {
        if (controller.signal.aborted || reqId !== requestIdRef.current) return
        setDetectError(cause instanceof Error ? cause.message : String(cause))
      })
      .finally(() => {
        if (reqId === requestIdRef.current) {
          setDetecting(false)
        }
      })

    return () => {
      controller.abort()
      for (const timer of Object.values(timers)) {
        clearTimeout(timer)
      }
      if (statusTimerRef.current) {
        clearTimeout(statusTimerRef.current)
      }
    }
  }, [])

  const applyDetectedAgent = useCallback(
    (agent: DetectedLocalAgent) => {
      if (agent.status !== 'ready') return
      if (onParentChange) {
        onParentChange('connection', agent.connection)
        if (agent.connection === 'dsh_desktop') {
          onParentChange('desktop_manifest', agent.desktop_manifest)
        } else {
          onParentChange('acp_command', agent.acp_command)
          onParentChange('acp_args', [...agent.acp_args])
        }
      } else {
        onChange?.(agent.connection)
      }
      const preview = formatLaunchPreview(agent)
      announceStatus(`已填入 ${agent.name}（${preview}），保存配置后生效`, 5000)
    },
    [announceStatus, onChange, onParentChange]
  )

  const handleCopyInstall = useCallback(
    async (agent: DetectedLocalAgent) => {
      if (!agent.install_command) return
      const ok = await copyTextToClipboard(agent.install_command)
      const prevTimer = copyTimersRef.current[agent.id]
      if (prevTimer) clearTimeout(prevTimer)
      setCopyStates((current) => ({ ...current, [agent.id]: ok ? 'copied' : 'failed' }))
      announceStatus(ok ? `已复制 ${agent.name} 安装命令` : `复制 ${agent.name} 安装命令失败`, 2500)
      copyTimersRef.current[agent.id] = setTimeout(() => {
        setCopyStates((current) => {
          if (!(agent.id in current)) return current
          const next = { ...current }
          delete next[agent.id]
          return next
        })
        delete copyTimersRef.current[agent.id]
      }, 2000)
    },
    [announceStatus]
  )

  const detectedAgents = (detectResult?.agents ?? []).filter(
    (item) => item.status === 'ready' || item.status === 'needs_adapter'
  )
  const undetectedAgents = (detectResult?.agents ?? []).filter(
    (item) => item.status === 'not_installed'
  )

  return (
    <div className="space-y-3">
      {children}

      <div
        className="border-border/70 bg-muted/20 space-y-3 rounded-lg border p-3 text-sm"
        aria-busy={detecting}
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <Terminal className="text-muted-foreground size-4 shrink-0" aria-hidden="true" />
            <span className="font-medium">本机已安装的 ACP Agent</span>
            {detectResult && (
              <Badge variant="outline" className="text-xs font-normal">
                {detectResult.ready_count > 0
                  ? `${detectResult.ready_count} 项可直接使用`
                  : '暂未检测到已安装 CLI'}
              </Badge>
            )}
          </div>
          <Button
            type="button"
            size="sm"
            variant="outline"
            className="h-7 gap-1.5 px-2.5 text-xs"
            disabled={detecting}
            onClick={() => void runDetection(true)}
          >
            <RefreshCw
              aria-hidden="true"
              className={cn('size-3.5 shrink-0', detecting && 'animate-spin')}
            />
            {detecting ? '探测中…' : '重新探测'}
          </Button>
        </div>

        <p className="text-muted-foreground text-xs">
          自动扫描本机已安装的 Codex、Claude Code、OpenCode、Gemini CLI、dsh 等支持 ACP 的工具，点「一键填入」即可写入下方连接配置。
        </p>

        {/* 独立礼貌实时区域（置于按钮外部，供一键填入与复制反馈播报） */}
        <div
          role="status"
          aria-live="polite"
          className={cn(
            'text-xs transition-opacity',
            statusMessage
              ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 rounded-md border px-2.5 py-1.5 opacity-100'
              : 'sr-only'
          )}
        >
          {statusMessage}
        </div>

        {detectError && (
          <div
            role="alert"
            className="border-destructive/40 bg-destructive/10 text-destructive flex items-center justify-between gap-2 rounded-md border px-2.5 py-1.5 text-xs"
          >
            <span>探测本机 Agent 失败：{detectError}</span>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="h-6 px-2 text-xs"
              onClick={() => void runDetection(true)}
            >
              重试
            </Button>
          </div>
        )}

        {detectedAgents.length > 0 && (
          <ul className="space-y-2">
            {detectedAgents.map((agent) => {
              const badge = statusBadgeMeta(agent)
              const active = isDetectedAgentActive(agent, parentValues)
              const launchPreview = formatLaunchPreview(agent)
              const copyState = copyStates[agent.id]
              return (
                <li
                  key={agent.id}
                  data-detected-agent={agent.id}
                  className={cn(
                    'bg-background space-y-2 rounded-md border p-2.5 transition-colors',
                    active && 'border-primary/60 ring-primary/20 ring-1'
                  )}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                      <span className="font-medium">{agent.name}</span>
                      <span className="text-muted-foreground text-xs">{agent.vendor}</span>
                      {agent.version && (
                        <Badge variant="secondary" className="h-5 px-1.5 font-mono text-[11px]">
                          v{agent.version}
                        </Badge>
                      )}
                      <Badge variant="outline" className={cn('h-5 px-1.5 text-[11px]', badge.className)}>
                        {badge.label}
                      </Badge>
                      {active && (
                        <Badge
                          variant="outline"
                          className="border-primary/40 bg-primary/10 text-primary h-5 gap-1 px-1.5 text-[11px]"
                        >
                          <CheckCircle2 className="size-3" aria-hidden="true" />
                          当前已选用
                        </Badge>
                      )}
                    </div>
                    {agent.status === 'ready' && (
                      <Button
                        type="button"
                        size="sm"
                        variant={active ? 'secondary' : 'default'}
                        className="h-7 px-2.5 text-xs"
                        aria-label={`${active ? '已应用' : '一键填入'} ${agent.name}`}
                        disabled={active}
                        onClick={() => applyDetectedAgent(agent)}
                      >
                        {active ? '已应用' : '一键填入'}
                      </Button>
                    )}
                  </div>

                  {launchPreview && (
                    <div className="text-muted-foreground flex flex-wrap items-center gap-1.5 text-xs">
                      <span>启动命令：</span>
                      <code className="bg-muted text-foreground rounded px-1.5 py-0.5 font-mono text-[11px] break-all select-all">
                        {launchPreview}
                      </code>
                    </div>
                  )}

                  {agent.auth_hint && (
                    <p
                      className={cn(
                        'text-xs',
                        agent.auth_ready
                          ? 'text-emerald-700 dark:text-emerald-300'
                          : 'text-amber-700 dark:text-amber-300'
                      )}
                    >
                      {agent.auth_hint}
                    </p>
                  )}

                  {agent.notes && <p className="text-muted-foreground text-xs">{agent.notes}</p>}

                  {(agent.status === 'needs_adapter' || agent.launch_mode === 'npx_adapter') &&
                    agent.install_command && (
                      <div className="bg-muted/40 flex items-center justify-between gap-2 rounded px-2 py-1 text-xs">
                        <code className="min-w-0 flex-1 overflow-x-auto font-mono text-[11px] select-all">
                          {agent.install_command}
                        </code>
                        <Button
                          type="button"
                          size="sm"
                          variant="ghost"
                          className="h-6 min-h-6 min-w-6 shrink-0 px-1.5 text-xs"
                          aria-label={`复制 ${agent.name} 安装命令`}
                          data-copied={copyState === 'copied' ? '' : undefined}
                          data-failed={copyState === 'failed' ? '' : undefined}
                          onClick={() => void handleCopyInstall(agent)}
                        >
                          {copyState === 'copied' ? (
                            <Check className="size-3.5 text-emerald-600" aria-hidden="true" />
                          ) : (
                            <Copy className="size-3.5" aria-hidden="true" />
                          )}
                        </Button>
                      </div>
                    )}
                </li>
              )
            })}
          </ul>
        )}

        {detectResult && detectedAgents.length === 0 && (
          <p className="text-muted-foreground text-xs">
            本机暂未检测到已安装的受支持 ACP Agent
            {detectResult.package_runners.length > 0
              ? `（检测到可用运行器：${detectResult.package_runners.join(' / ')}，安装对应 CLI 后点「重新探测」即可一键添加）`
              : '；安装下方任意受支持工具后点「重新探测」即可一键添加'}
            。
          </p>
        )}

        {undetectedAgents.length > 0 && (
          <details
            className="border-border/60 rounded-md border px-2.5 py-2 text-xs"
            open={undetectedExpanded ?? detectedAgents.length === 0}
            onToggle={(event) => setUndetectedExpanded(event.currentTarget.open)}
          >
            <summary className="text-muted-foreground hover:text-foreground cursor-pointer font-medium">
              未在本机检测到的其他受支持 ACP Agent（{undetectedAgents.length} 项）
            </summary>
            <ul className="mt-2.5 space-y-2">
              {undetectedAgents.map((agent) => {
                const copyState = copyStates[agent.id]
                return (
                  <li
                    key={agent.id}
                    className="border-border/50 bg-background/70 flex flex-col gap-1.5 rounded border p-2"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="text-foreground font-medium">{agent.name}</span>
                        <span className="text-muted-foreground">{agent.vendor}</span>
                      </div>
                      <span className="text-muted-foreground">{agent.description}</span>
                    </div>
                    {agent.install_command && (
                      <div className="bg-muted/40 flex items-center justify-between gap-2 rounded px-2 py-1">
                        <code className="min-w-0 flex-1 overflow-x-auto font-mono text-[11px] select-all">
                          {agent.install_command}
                        </code>
                        <Button
                          type="button"
                          size="sm"
                          variant="ghost"
                          className="h-6 min-h-6 min-w-6 shrink-0 px-1.5 text-xs"
                          aria-label={`复制 ${agent.name} 安装命令`}
                          data-copied={copyState === 'copied' ? '' : undefined}
                          data-failed={copyState === 'failed' ? '' : undefined}
                          onClick={() => void handleCopyInstall(agent)}
                        >
                          {copyState === 'copied' ? (
                            <Check className="size-3.5 text-emerald-600" aria-hidden="true" />
                          ) : (
                            <Copy className="size-3.5" aria-hidden="true" />
                          )}
                        </Button>
                      </div>
                    )}
                  </li>
                )
              })}
            </ul>
          </details>
        )}
      </div>

      {parentValues?.connection === 'dsh' && (
        <details className="rounded-lg border p-3 text-sm">
          <summary className="cursor-pointer font-medium">{t('chat.agent.dshSetup')}</summary>
          <ol className="text-muted-foreground mt-3 list-decimal space-y-2 pl-5">
            <li>
              {t('chat.agent.dshInstall')}{' '}
              <code className="select-all">npm install -g @deepseek-ai/dsh</code>
            </li>
            <li>
              {t('chat.agent.dshModel')} <code className="select-all">dsh web</code>
            </li>
            <li>{t('chat.agent.dshEnable')}</li>
          </ol>
          <p className="text-muted-foreground mt-3">
            {t('chat.agent.dshCommand')} <code>dsh --profile acp</code>
          </p>
        </details>
      )}
      {parentValues?.connection === 'dsh_desktop' && (
        <details open className="rounded-lg border p-3 text-sm">
          <summary className="cursor-pointer font-medium">{t('chat.agent.desktopSetup')}</summary>
          <p className="text-muted-foreground mt-3">{t('chat.agent.desktopInstall')}</p>
          <code className="mt-2 block overflow-x-auto text-xs select-all">
            dsh plugin --profile desktop add
            https://github.com/SengokuCola/dsh-maibot-bridge/releases/download/v0.1.1/dsh-maibot-bridge-0.1.1.tgz
          </code>
          <p className="text-muted-foreground mt-3">{t('chat.agent.desktopConnect')}</p>
        </details>
      )}
    </div>
  )
}

export function AgentCustomArgs({ children, parentValues }: FieldHookComponentProps) {
  return parentValues?.connection === 'custom' ? children : null
}

export function AgentACPField({ children, parentValues, fieldPath }: FieldHookComponentProps) {
  if (
    parentValues?.connection === 'dsh_desktop' &&
    [
      'agent.acp_command',
      'agent.acp_env',
      'agent.session_scope',
      'agent.max_chat_sessions',
      'agent.max_concurrent_turns',
    ].includes(fieldPath)
  )
    return null
  return children
}

export function AgentDesktopField({ children, parentValues }: FieldHookComponentProps) {
  return parentValues?.connection === 'dsh_desktop' ? children : null
}
