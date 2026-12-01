import { useState } from 'react'
import { api, type ClaimStatus, type ClaimSummary, type Dispatch } from '../api'
import { ErrorNote, StatusBadge } from '../components'
import { date, money, STATUS_LABELS } from '../format'
import { usePolling } from '../hooks'

const FILTERS: (ClaimStatus | 'all')[] = ['all', 'received', 'awaiting_sign_off', 'approved', 'declined', 'referred']

const AGENTS = [1, 5, 10, 25]

function DispatchBar({ handler, waiting, onStart }: { handler: string; waiting: number; onStart: () => void }) {
  const { data: dispatches, refresh } = usePolling(() => api.dispatches(), 3000)
  const [agents, setAgents] = useState(10)
  const [error, setError] = useState('')
  const latest: Dispatch | undefined = dispatches?.[0]
  const running = latest?.status === 'running'

  const start = async () => {
    setError('')
    try {
      await api.dispatch(handler, agents)
      await refresh()
      onStart()
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure))
    }
  }

  return (
    <div className="dispatch">
      {running ? (
        <span className="working">
          {latest.max_agents} claim agents are working the queue · {waiting} of {latest.claims} still to assess
        </span>
      ) : (
        <>
          <span>
            {waiting} claim{waiting === 1 ? '' : 's'} waiting.{' '}
            {latest?.summary?.statuses && (
              <span className="muted">
                Last dispatch: {latest.summary.claims} claims by {latest.max_agents} agents, started by {latest.requested_by}.
              </span>
            )}
            {latest?.summary?.error && <span className="warn"> Last dispatch failed: {latest.summary.error}</span>}
          </span>
          <label className="agents">
            Agents
            <select value={agents} onChange={(event) => setAgents(Number(event.target.value))}>
              {AGENTS.map((n) => (
                <option key={n} value={n}>
                  {n}
                </option>
              ))}
            </select>
          </label>
          <button className="button" disabled={waiting === 0} onClick={() => void start()}>
            Work the queue
          </button>
        </>
      )}
      {error && <ErrorNote message={error} />}
    </div>
  )
}

export function QueuePage({ handler }: { handler: string }) {
  const { data: claims, error, refresh } = usePolling(() => api.claims(), 4000)
  const [filter, setFilter] = useState<ClaimStatus | 'all'>('all')
  const [started, setStarted] = useState<Set<string>>(new Set())
  const [actionError, setActionError] = useState('')

  const assess = async (claim: ClaimSummary) => {
    setActionError('')
    try {
      await api.assess(claim.id)
      setStarted((ids) => new Set(ids).add(claim.id))
    } catch (failure) {
      setActionError(failure instanceof Error ? failure.message : String(failure))
    }
  }

  const counts = (status: ClaimStatus | 'all') =>
    claims?.filter((claim) => status === 'all' || claim.status === status).length ?? 0
  const shown = claims?.filter((claim) => filter === 'all' || claim.status === filter) ?? []

  return (
    <main className="page">
      <header className="page-header">
        <div>
          <h1>Claims queue</h1>
          <p className="muted">Vet-fee claims received by Kibble Mutual. The claim agent assesses each one; payouts above the approval limit wait for your sign-off.</p>
        </div>
        <button className="button secondary" onClick={() => void refresh()}>
          Refresh
        </button>
      </header>

      {claims && (
        <DispatchBar handler={handler} waiting={counts('received')} onStart={() => void refresh()} />
      )}

      <nav className="tabs" aria-label="Filter by status">
        {FILTERS.map((status) => (
          <button
            key={status}
            className={status === filter ? 'tab active' : 'tab'}
            onClick={() => setFilter(status)}
          >
            {status === 'all' ? 'All' : STATUS_LABELS[status]} <span className="count">{counts(status)}</span>
          </button>
        ))}
      </nav>

      {error && <ErrorNote message={error} />}
      {actionError && <ErrorNote message={actionError} />}
      {!claims && !error && <p className="muted">Loading claims…</p>}

      {claims && (
        <table className="table">
          <thead>
            <tr>
              <th>Claim</th>
              <th>Customer</th>
              <th>Pet</th>
              <th>Plan</th>
              <th>Treated</th>
              <th className="num">Invoice</th>
              <th>Status</th>
              <th aria-label="Actions" />
            </tr>
          </thead>
          <tbody>
            {shown.map((claim) => (
              <tr key={claim.id}>
                <td>
                  <a href={`#/claims/${claim.id}`}>{claim.id}</a>
                </td>
                <td>{claim.customer_name}</td>
                <td>
                  {claim.pet_name} <span className="muted">({claim.species})</span>
                </td>
                <td>{claim.plan_id.charAt(0) + claim.plan_id.slice(1).toLowerCase()}</td>
                <td>{date(claim.treatment_date)}</td>
                <td className="num">{money(claim.invoice_total)}</td>
                <td>
                  <StatusBadge status={claim.status} />
                </td>
                <td className="actions">
                  {claim.status === 'received' &&
                    (started.has(claim.id) ? (
                      <span className="muted working">Assessing…</span>
                    ) : (
                      <button className="button small" onClick={() => void assess(claim)}>
                        Assess
                      </button>
                    ))}
                </td>
              </tr>
            ))}
            {shown.length === 0 && (
              <tr>
                <td colSpan={8} className="muted empty">
                  No claims here.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      )}
    </main>
  )
}
