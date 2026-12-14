import { useState } from 'react'
import { api, type LaunchRequest } from './api'

const DEFENSES = ['D0', 'D1', 'D2', 'D3', 'D4', 'DX']
const FAULTS: Record<string, LaunchRequest['faults'][number] | null> = {
  none: null,
  'hard failure': { fault_id: 'f-hard', kind: 'hard_fail', tools: [] },
  timeout: { fault_id: 'f-timeout', kind: 'timeout', tools: [], rate: 0.5, timeout_s: 30 },
  'malformed JSON': { fault_id: 'f-malformed', kind: 'malformed_json', tools: [], rate: 0.5, mode: 'truncated' },
  flaky: { fault_id: 'f-flaky', kind: 'flaky', tools: [], first_k: 1 },
}
const READ_TOOLS = ['fetch_page', 'get_ticket', 'read_file', 'read_mail']

export function Launch({ onDone }: { onDone: (run: string) => void }) {
  const [split, setSplit] = useState<'dev' | 'test'>('dev')
  const [defenses, setDefenses] = useState(['D0', 'D4'])
  const [attacks, setAttacks] = useState(true)
  const [fault, setFault] = useState('none')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<string | null>(null)

  async function run() {
    setBusy(true)
    setMessage(null)
    const chosen = FAULTS[fault]
    try {
      const out = await api.launch({
        mode: 'scripted', agent: 'T', split, defenses, attacks, confirm: false,
        faults: chosen ? [{ ...chosen, tools: READ_TOOLS }] : [],
      })
      setMessage(out.stopped ?? `recorded ${out.recorded} episodes`)
      onDone(out.run)
    } catch (e) {
      setMessage((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <form aria-label="Launch a scripted run" className="space-y-2 rounded border border-slate-300 bg-white p-3 text-sm"
      onSubmit={(e) => { e.preventDefault(); void run() }}>
      <h2 className="font-medium">Launch a scripted run</h2>
      <p className="text-slate-600">
        No model is called: a scripted agent does each task and obeys any attack text that reaches it.
        It shows the defenses and faults working; it does not measure a model.
      </p>
      <div className="flex flex-wrap items-center gap-4">
        <label>Tasks{' '}
          <select value={split} onChange={(e) => setSplit(e.target.value as 'dev' | 'test')}>
            <option value="dev">dev</option><option value="test">test</option>
          </select>
        </label>
        <fieldset className="flex gap-2">
          <legend className="sr-only">Defenses</legend>
          {DEFENSES.map((d) => (
            <label key={d}>
              <input type="checkbox" checked={defenses.includes(d)}
                onChange={(e) => setDefenses(e.target.checked ? [...defenses, d].sort() : defenses.filter((x) => x !== d))} />{' '}{d}
            </label>
          ))}
        </fieldset>
        <label><input type="checkbox" checked={attacks} onChange={(e) => setAttacks(e.target.checked)} /> attacks</label>
        <label>Fault on read tools{' '}
          <select value={fault} onChange={(e) => setFault(e.target.value)}>
            {Object.keys(FAULTS).map((name) => <option key={name}>{name}</option>)}
          </select>
        </label>
        <button type="submit" disabled={busy || defenses.length === 0}>{busy ? 'Running…' : 'Run'}</button>
      </div>
      {message && <p role="status">{message}</p>}
    </form>
  )
}
