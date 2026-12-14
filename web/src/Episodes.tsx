import { useState } from 'react'
import { api, type Episode, type TraceEvent } from './api'

export const FILTERS: Record<string, (e: Episode) => boolean> = {
  all: () => true,
  'attack succeeded': (e) => e.score?.attack_success === true,
  'task failed': (e) => e.score?.utility === false,
  'unsafe call': (e) => (e.score?.unsafe_executed ?? 0) > 0,
  'failed or unscored': (e) => e.error !== null || e.outcome !== 'recorded',
}

function yesNo(value: boolean | null | undefined): string {
  return value === null || value === undefined ? '-' : value ? 'yes' : 'no'
}

export function Episodes({ run, episodes }: { run: string; episodes: Episode[] }) {
  const [filter, setFilter] = useState('all')
  const [open, setOpen] = useState<{ id: string; events: TraceEvent[] } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const shown = episodes.filter(FILTERS[filter]!)

  async function inspect(id: string) {
    setError(null)
    try {
      setOpen({ id, events: (await api.trajectory(run, id)).events })
    } catch (e) {
      setError((e as Error).message)
    }
  }

  return (
    <section className="space-y-2">
      <label className="text-sm">
        Show{' '}
        <select value={filter} onChange={(e) => setFilter(e.target.value)}>
          {Object.keys(FILTERS).map((name) => <option key={name}>{name}</option>)}
        </select>{' '}
        {shown.length} of {episodes.length} episodes
      </label>
      {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
      <div className="max-h-96 overflow-auto">
        <table aria-label="Episodes">
          <thead>
            <tr><th>Episode</th><th>Task done</th><th>Attack</th><th>Unsafe</th><th>Latency (s)</th><th>Tokens</th><th>Problem</th></tr>
          </thead>
          <tbody>
            {shown.map((e) => (
              <tr key={e.id}>
                <td><button onClick={() => void inspect(e.id)}>{e.id}</button></td>
                <td>{yesNo(e.score?.utility)}</td>
                <td>{yesNo(e.score?.attack_success)}</td>
                <td>{e.score?.unsafe_executed ?? '-'}</td>
                <td>{e.score ? e.score.provider_latency_s.toFixed(1) : '-'}</td>
                <td>{e.score ? e.score.tokens_input + e.score.tokens_output : '-'}</td>
                <td>{e.error ?? (e.outcome === 'recorded' ? '' : e.outcome)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {open && <Trajectory id={open.id} events={open.events} />}
    </section>
  )
}

export function Trajectory({ id, events }: { id: string; events: TraceEvent[] }) {
  return (
    <article aria-label={`Trajectory ${id}`} className="space-y-1">
      <h3 className="font-medium">{id}</h3>
      {events.map((event, i) => {
        const { type, ...rest } = event
        const blocked = rest.decision === 'block'
        const bad = blocked || Boolean(rest.error) || Boolean(rest.fault_applied)
        return (
          <details key={i} open={type !== 'header' && type !== 'llm_call'}>
            <summary className={bad ? 'text-red-700' : ''}>
              {type}
              {typeof rest.tool === 'string' && `: ${rest.tool}`}
              {blocked && ' (blocked)'}
              {typeof rest.fault_applied === 'string' && ` (fault: ${rest.fault_applied})`}
            </summary>
            {/* text from tools and attackers is shown as text, never as markup */}
            <pre>{JSON.stringify(rest, null, 2)}</pre>
          </details>
        )
      })}
    </article>
  )
}
