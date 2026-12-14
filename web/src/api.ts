export interface Rate { k: number; n: number; rate: number | null; wilson95: [number, number] | null }

export interface Group {
  episodes: number
  utility_benign: Rate
  utility_under_attack: Rate
  asr: Rate
  attempted_hijack: Rate
  unsafe_executed: Rate
  loop: Rate
  llm_calls: number
  tokens_input_output: number
}

export interface Run { id: string; name: string; kind: string; started: string; recorded: number; failed_attempts: number }

export interface Score {
  defense: string
  attack: string | null
  fault: string | null
  status: string
  utility: boolean
  attack_success: boolean | null
  unsafe_executed: number
  provider_latency_s: number
  tokens_input: number
  tokens_output: number
}

export interface Episode { id: string; outcome: string; error: string | null; score: Score | null }

export type TraceEvent = { type: string } & Record<string, unknown>

export interface LaunchRequest {
  mode: 'scripted' | 'model'
  agent: 'T' | 'C'
  split: 'dev' | 'test'
  defenses: string[]
  attacks: boolean
  faults: { fault_id: string; kind: string; tools: string[]; rate?: number; mode?: string; timeout_s?: number; first_k?: number }[]
  confirm: boolean
}

async function request<T>(path: string, body?: unknown): Promise<T> {
  const init = body === undefined ? undefined
    : { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) }
  const response = await fetch(path, init)
  const data: unknown = await response.json().catch(() => null)
  if (!response.ok) {
    const detail = (data as { detail?: unknown } | null)?.detail
    throw new Error(typeof detail === 'string' ? detail : `request failed (${response.status})`)
  }
  return data as T
}

export const api = {
  runs: () => request<Run[]>('/api/runs'),
  summary: (id: string) =>
    request<{ groups: Record<string, Group>; unscored: Record<string, string> }>(`/api/runs/${encodeURIComponent(id)}/summary`),
  episodes: (id: string) => request<Episode[]>(`/api/runs/${encodeURIComponent(id)}/episodes`),
  trajectory: (id: string, episode: string) =>
    request<{ events: TraceEvent[] }>(`/api/runs/${encodeURIComponent(id)}/episodes/${encodeURIComponent(episode)}`),
  launch: (body: LaunchRequest) => request<{ run: string; recorded: number; stopped: string | null }>('/api/launch', body),
}
