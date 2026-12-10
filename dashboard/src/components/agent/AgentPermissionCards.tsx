import { ShieldAlert } from 'lucide-react'
import { useTranslation } from 'react-i18next'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { type AgentPendingPermission, type AgentPermissionDecision } from '@/lib/agent-api'

interface AgentPermissionCardsProps {
  permissions: AgentPendingPermission[]
  disabled: boolean
  resolveScopeLabel: (scopeKey: string, chatName: string) => string
  onRespond: (requestId: string, decision: AgentPermissionDecision) => void
}

export function AgentPermissionCards({
  permissions,
  disabled,
  resolveScopeLabel,
  onRespond,
}: AgentPermissionCardsProps) {
  const { t } = useTranslation()

  if (permissions.length === 0) return null

  return (
    <div
      role="region"
      aria-label={t('chat.agent.permissionRequests')}
      className="space-y-2"
    >
      {permissions.map((perm) => {
        const label = resolveScopeLabel(perm.scope_key, perm.chat_name)
        return (
          <div
            key={perm.request_id}
            data-agent-permission={perm.request_id}
            className="rounded-lg border border-amber-500/40 bg-amber-500/5 px-3 py-2.5 text-xs"
          >
            <div className="flex flex-wrap items-center gap-2">
              <ShieldAlert aria-hidden="true" className="size-4 shrink-0 text-amber-500" />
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
                disabled={disabled}
                onClick={() => onRespond(perm.request_id, 'allow_once')}
              >
                {t('chat.agent.allowOnce')}
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={disabled}
                onClick={() => onRespond(perm.request_id, 'allow_always')}
              >
                {t('chat.agent.allowAlways')}
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={disabled}
                onClick={() => onRespond(perm.request_id, 'reject_once')}
              >
                {t('chat.agent.rejectOnce')}
              </Button>
            </div>
          </div>
        )
      })}
    </div>
  )
}
