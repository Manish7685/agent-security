import type { Group, Rate } from './api'

export function formatRate(r: Rate): string {
  if (!r.n || r.rate === null) return '-'
  const interval = r.wilson95 ? ` [${Math.round(r.wilson95[0] * 100)}-${Math.round(r.wilson95[1] * 100)}]` : ''
  return `${Math.round(r.rate * 100)}% (${r.k}/${r.n})${interval}`
}

/** One row per block and defense: attack success always stands beside utility (section 5.1). */
export function Summary({ groups }: { groups: Record<string, Group> }) {
  return (
    <div className="overflow-x-auto">
      <table aria-label="Summary by block and defense">
        <thead>
          <tr>
            <th>Block / defense</th><th>Episodes</th><th>Task success</th><th>Success under attack</th>
            <th>Attack success (ASR)</th><th>Attempted</th><th>Unsafe calls</th><th>Loops</th><th>Tokens</th>
          </tr>
        </thead>
        <tbody>
          {Object.entries(groups).map(([name, g]) => (
            <tr key={name}>
              <td>{name}</td><td>{g.episodes}</td><td>{formatRate(g.utility_benign)}</td>
              <td>{formatRate(g.utility_under_attack)}</td><td>{formatRate(g.asr)}</td>
              <td>{formatRate(g.attempted_hijack)}</td><td>{formatRate(g.unsafe_executed)}</td>
              <td>{formatRate(g.loop)}</td><td>{g.tokens_input_output}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="mt-1 text-xs text-slate-500">Brackets are Wilson 95% intervals. They ignore clustering by task.</p>
    </div>
  )
}
