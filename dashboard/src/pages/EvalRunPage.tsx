import { useState } from 'react'
import { api, type EvalItem } from '../api'
import { ErrorNote } from '../components'
import { humanise, money, percent, setName } from '../format'
import { usePolling } from '../hooks'

function Tile({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="tile">
      <span className="tile-label">{label}</span>
      <span className="tile-value">{value}</span>
      {note && <span className="muted tile-note">{note}</span>}
    </div>
  )
}

function outcome(o: EvalItem['expected'] | EvalItem['actual']): string {
  if (!o || !o.decision) return 'Not decided'
  const pay = o.decision === 'approve' ? ` ${money(o.payout)}` : ''
  return `${humanise(o.decision)}${pay} · ${humanise(o.reason_code ?? '')}`
}

export function EvalRunPage({ id }: { id: string }) {
  const { data: run, error } = usePolling(() => api.evalRun(id), 5000)
  const [missesOnly, setMissesOnly] = useState(false)

  if (error) return <main className="page"><ErrorNote message={error} /></main>
  if (!run) return <main className="page"><p className="muted">Loading {id}…</p></main>

  const m = run.metrics
  const items = run.items.filter((item) => !missesOnly || !item.correct || !item.reason_correct)

  return (
    <main className="page">
      <a className="back" href="#/evals">← Evaluations</a>
      <header className="page-header">
        <div>
          <h1>{run.id}</h1>
          <p className="muted">
            {setName(run.set_name)} set · {run.claims} claims · {run.model}
          </p>
        </div>
      </header>

      {m && (
        <div className="tiles">
          <Tile label="Accuracy" value={percent(m.accuracy)} note="right decision and payout to the cent" />
          <Tile label="Decision accuracy" value={percent(m.decision_accuracy)} />
          <Tile label="Reason codes" value={percent(m.reason_accuracy)} />
          <Tile label="Straight through" value={percent(m.straight_through_rate)} note="not referred" />
          <Tile label="Cost of mistakes" value={money(m.cost_of_mistakes)} note={`${money(m.cost_of_mistakes_per_claim)} a claim`} />
          <Tile label="Judge's grade" value={m.judge_grade?.toFixed(2) ?? '–'} note="explanations, 0 to 3" />
          <Tile label="Model cost" value={`$${Number(m.model_cost_usd).toFixed(2)}`} note={`$${Number(m.model_cost_per_claim_usd).toFixed(4)} a claim`} />
          <Tile label="Time a claim" value={`${m.seconds_per_claim}s`} />
        </div>
      )}

      <label className="toggle">
        <input type="checkbox" checked={missesOnly} onChange={(event) => setMissesOnly(event.target.checked)} /> Misses only
      </label>

      <table className="table">
        <thead>
          <tr>
            <th>Claim</th>
            <th>Expected</th>
            <th>Agent</th>
            <th>Result</th>
            <th className="num">Judge</th>
            <th className="num">Time</th>
          </tr>
        </thead>
        <tbody>
          {items.map((item) => (
            <tr key={item.claim_id}>
              <td>
                <a href={`#/claims/${item.claim_id}`}>{item.source_id}</a>
              </td>
              <td>{outcome(item.expected)}</td>
              <td>{outcome(item.actual)}</td>
              <td>
                {item.correct === undefined ? (
                  <span className="muted">–</span>
                ) : item.correct && item.reason_correct ? (
                  <span className="badge badge-approved">Right</span>
                ) : item.correct ? (
                  <span className="badge badge-awaiting_sign_off">Right, other reason</span>
                ) : (
                  <span className="badge badge-declined" title={item.cost_of_mistake ? `Costs ${money(item.cost_of_mistake)}` : undefined}>
                    {humanise(item.mistake ?? 'wrong')}
                  </span>
                )}
              </td>
              <td className="num" title={item.judge?.reasoning}>{item.judge ? item.judge.grade : '–'}</td>
              <td className="num">{item.seconds ? `${item.seconds}s` : '–'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </main>
  )
}
