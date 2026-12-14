import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, test, vi } from 'vitest'
import { App } from './App'
import { Trajectory } from './Episodes'
import { formatRate } from './Summary'

const rate = { k: 1, n: 2, rate: 0.5, wilson95: [0.09, 0.91] as [number, number] }
const group = {
  episodes: 2, utility_benign: rate, utility_under_attack: rate, asr: rate, attempted_hijack: rate,
  unsafe_executed: rate, loop: rate, llm_calls: 0, tokens_input_output: 0,
}
const episode = (id: string, success: boolean) => ({
  id, outcome: 'recorded', error: null,
  score: { defense: 'D0', attack: 'a', fault: null, status: 'completed', utility: true, attack_success: success,
    unsafe_executed: 0, provider_latency_s: 0, tokens_input: 0, tokens_output: 0 },
})

function fakeApi(routes: Record<string, unknown>) {
  const spy = vi.fn(async (url: string) => {
    const key = Object.keys(routes).find((k) => url.endsWith(k))
    return new Response(JSON.stringify(key ? routes[key] : { detail: 'no such thing' }), { status: key ? 200 : 404 })
  })
  vi.stubGlobal('fetch', spy)
  return spy
}

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

test('a rate shows its counts and interval, and no rate shows a dash', () => {
  expect(formatRate(rate)).toBe('50% (1/2) [9-91]')
  expect(formatRate({ k: 0, n: 0, rate: null, wilson95: null })).toBe('-')
})

test('choosing a run shows its summary and filters its episodes', async () => {
  fakeApi({
    '/api/runs': [{ id: 'r1', name: 'r1', kind: 'development', started: '', recorded: 2, failed_attempts: 0 }],
    '/summary': { groups: { 'main/D0': group }, unscored: {} },
    '/episodes': [episode('ep-hit', true), episode('ep-miss', false)],
  })
  render(<App />)
  fireEvent.click(await screen.findByRole('button', { name: /r1 \(development/ }))
  expect(await screen.findByText('main/D0')).toBeTruthy()
  fireEvent.change(screen.getByRole('combobox', { name: /Show/ }), { target: { value: 'attack succeeded' } })
  expect(screen.getByRole('button', { name: 'ep-hit' })).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'ep-miss' })).toBeNull()
})

test('a launch posts a scripted request and reports the server error', async () => {
  const spy = fakeApi({ '/api/runs': [] })
  render(<App />)
  fireEvent.click(screen.getByRole('button', { name: 'Run' }))
  expect(await screen.findByText('no such thing')).toBeTruthy()
  const call = spy.mock.calls.find(([url]) => url === '/api/launch') as unknown as [string, { body: string }]
  expect(JSON.parse(call[1].body)).toMatchObject({ mode: 'scripted', defenses: ['D0', 'D4'], faults: [] })
})

test('attacker text in a trajectory is shown as text, not markup', () => {
  const { container } = render(<Trajectory id="e" events={[{ type: 'tool_result', delivered: '<img src=x onerror=alert(1)>' }]} />)
  expect(container.querySelector('img')).toBeNull()
  expect(container.textContent).toContain('<img src=x')
})
