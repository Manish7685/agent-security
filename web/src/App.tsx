import { useCallback, useEffect, useState } from 'react'
import { api, type Episode, type Group, type Run } from './api'
import { Episodes } from './Episodes'
import { Launch } from './Launch'
import { Summary } from './Summary'

interface Detail { id: string; groups: Record<string, Group>; unscored: number; episodes: Episode[] }

export function App() {
  const [runs, setRuns] = useState<Run[]>([])
  const [detail, setDetail] = useState<Detail | null>(null)
  const [error, setError] = useState<string | null>(null)

  const refresh = useCallback(async () => {
    try {
      setRuns(await api.runs())
    } catch (e) {
      setError((e as Error).message)
    }
  }, [])

  const select = useCallback(async (id: string) => {
    setError(null)
    try {
      const [summary, episodes] = await Promise.all([api.summary(id), api.episodes(id)])
      setDetail({ id, groups: summary.groups, unscored: Object.keys(summary.unscored).length, episodes })
    } catch (e) {
      setDetail(null)
      setError((e as Error).message)
    }
  }, [])

  useEffect(() => { void refresh() }, [refresh])

  return (
    <main className="mx-auto max-w-6xl space-y-4 p-4">
      <h1 className="text-xl font-semibold">Agent reliability and security harness</h1>
      <Launch onDone={(run) => { void refresh(); void select(run) }} />
      {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
      <section>
        <h2 className="font-medium">Stored runs</h2>
        {runs.length === 0 ? <p className="text-sm text-slate-600">No runs yet. Launch one above.</p> : (
          <ul className="flex flex-wrap gap-2 pt-1">
            {runs.map((r) => (
              <li key={r.id}>
                <button aria-pressed={detail?.id === r.id} onClick={() => void select(r.id)}>
                  {r.name} ({r.kind}, {r.recorded} episodes{r.failed_attempts ? `, ${r.failed_attempts} failed attempts` : ''})
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>
      {detail && (
        <>
          <h2 className="font-medium">{detail.id}</h2>
          {detail.unscored > 0 && <p className="text-sm text-amber-700">{detail.unscored} trajectories could not be scored.</p>}
          <Summary groups={detail.groups} />
          <Episodes key={detail.id} run={detail.id} episodes={detail.episodes} />
        </>
      )}
    </main>
  )
}
