import { AgentWorkspace } from '@/components/agent/AgentWorkspace'
import { agentApi } from '@/lib/agent-api'

export function AgentPage({
  embedded = false,
  framed = true,
}: {
  embedded?: boolean
  framed?: boolean
} = {}) {
  return (
    <AgentWorkspace
      api={agentApi}
      titleKey="sidebar.menu.agent"
      embedded={embedded}
      framed={framed}
    />
  )
}
