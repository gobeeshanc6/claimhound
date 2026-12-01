import { useState } from 'react'
import { api, type ClaimStatus, type ClaimSummary } from '../api'
import { ErrorNote, StatusBadge } from '../components'
import { date, money, STATUS_LABELS } from '../format'
import { usePolling } from '../hooks'

const FILTERS: (ClaimStatus | 'all')[] = ['all', 'received', 'awaiting_sign_off', 'approved', 'declined', 'referred']

export function QueuePage() {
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
