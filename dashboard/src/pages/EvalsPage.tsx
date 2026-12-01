import { api } from '../api'
import { ErrorNote } from '../components'
import { money, percent, setName } from '../format'
import { usePolling } from '../hooks'

export function EvalsPage() {
  const { data: runs, error } = usePolling(() => api.evals(), 5000)

  return (
    <main className="page">
      <header className="page-header">
        <div>
          <h1>Evaluations</h1>
          <p className="muted">
            Each run has the claim agent decide fresh copies of a labelled set. Its decisions are scored against what an
            experienced handler decided, and an LLM judge grades each explanation. Start one with{' '}
            <code>uv run -m claimhound.evals --set eval</code>.
          </p>
        </div>
      </header>
      {error && <ErrorNote message={error} />}
      {runs && runs.length === 0 && <p className="muted">No evaluation runs yet.</p>}
      {runs && runs.length > 0 && (
        <table className="table">
          <thead>
            <tr>
              <th>Run</th>
              <th>Set</th>
              <th>Model</th>
              <th className="num">Accuracy</th>
              <th className="num">Decisions</th>
              <th className="num">Straight through</th>
              <th className="num">Cost of mistakes</th>
              <th className="num">Judge</th>
              <th className="num">Cost a claim</th>
              <th className="num">Time a claim</th>
            </tr>
          </thead>
          <tbody>
            {runs.map((run) => {
              const m = run.metrics
              return (
                <tr key={run.id}>
                  <td>
                    <a href={`#/evals/${run.id}`}>{run.id}</a>
                  </td>
                  <td>
                    {setName(run.set_name)} <span className="muted">({run.claims})</span>
                  </td>
                  <td className="muted">{run.model}</td>
                  {m ? (
                    <>
                      <td className="num strong">{percent(m.accuracy)}</td>
                      <td className="num">{percent(m.decision_accuracy)}</td>
                      <td className="num">{percent(m.straight_through_rate)}</td>
                      <td className="num">{money(m.cost_of_mistakes)}</td>
                      <td className="num">{m.judge_grade?.toFixed(2) ?? '–'}</td>
                      <td className="num">${Number(m.model_cost_per_claim_usd).toFixed(4)}</td>
                      <td className="num">{m.seconds_per_claim}s</td>
                    </>
                  ) : (
                    <td colSpan={7} className="muted working">
                      Running…
                    </td>
                  )}
                </tr>
              )
            })}
          </tbody>
        </table>
      )}
    </main>
  )
}
