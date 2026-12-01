import { useState } from 'react'
import { api, type AgentConfig, type EvalMetrics, type Handler, type Round } from '../api'
import { Card, ErrorNote, Facts } from '../components'
import { humanise, money, percent } from '../format'
import { usePolling } from '../hooks'

const ROUND_STATUS: Record<Round['status'], string> = {
  running: 'The improver is studying the latest evaluation…',
  awaiting_approval: 'A proposal is waiting for a senior handler',
  evaluating: 'Evaluating the approved version on the held-out set…',
  finished: 'Finished',
}

function mean(runs: EvalMetrics[], key: keyof EvalMetrics): number | null {
  const values = runs.map((run) => Number(run[key])).filter((value) => !Number.isNaN(value))
  return values.length ? values.reduce((a, b) => a + b, 0) / values.length : null
}

function Diff({ text }: { text: string }) {
  return (
    <pre className="diff">
      {text.split('\n').map((line, index) => (
        <span key={index} className={line.startsWith('+') && !line.startsWith('+++') ? 'added' : line.startsWith('-') && !line.startsWith('---') ? 'removed' : undefined}>
          {line}
          {'\n'}
        </span>
      ))}
    </pre>
  )
}

function Proposal({ round, handler, onChange }: { round: Round; handler: Handler; onChange: () => Promise<void> }) {
  const [note, setNote] = useState('')
  const [error, setError] = useState('')
  const proposal = round.proposal
  if (!proposal) return null

  const review = async (approve: boolean) => {
    setError('')
    try {
      await api.reviewRound(round.id, approve, note)
      setNote('')
      await onChange()
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure))
    }
  }

  return (
    <Card title={`Proposed version ${proposal.version}`} aside={<span className="muted">{proposal.model}</span>}>
      <p className="prose">{proposal.reason}</p>
      <Diff text={proposal.diff || '(the instructions are unchanged)'} />
      {round.notes.length > 0 && (
        <p className="muted small">Earlier proposals in this round were rejected: {round.notes.map((n) => `“${n}”`).join(' ')}</p>
      )}
      {round.status === 'awaiting_approval' && (
        <>
          <label className="field">
            Note
            <textarea value={note} onChange={(event) => setNote(event.target.value)} rows={2} placeholder="Needed to reject it: the improver reads your note" />
          </label>
          <div className="button-row">
            <button className="button" disabled={handler.role !== 'senior'} onClick={() => void review(true)}>
              Approve and evaluate on the held-out set
            </button>
            <button className="button secondary" disabled={handler.role !== 'senior'} onClick={() => void review(false)}>
              Reject
            </button>
          </div>
          {handler.role !== 'senior' && <p className="muted small">Only a senior handler can approve a new version.</p>}
          {error && <ErrorNote message={error} />}
        </>
      )}
    </Card>
  )
}

export function ImprovementPage({ handler }: { handler: Handler }) {
  const versions = usePolling(() => api.versions(), 5000)
  const rounds = usePolling(() => api.rounds(), 3000)
  const [error, setError] = useState('')
  const current: AgentConfig | undefined = versions.data?.find((v) => v.status === 'current')
  const open = rounds.data?.find((round) => round.status !== 'finished')

  const start = async () => {
    setError('')
    try {
      await api.startRound()
      await rounds.refresh()
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure))
    }
  }

  const refresh = async () => {
    await rounds.refresh()
    await versions.refresh()
  }

  return (
    <main className="page">
      <header className="page-header">
        <div>
          <h1>Improvement</h1>
          <p className="muted">
            The improver studies an evaluation of the claim agent and proposes a new version of its instructions and model. A senior
            handler approves it, then it is evaluated on the held-out set, which the improver never sees, and kept only if it is no worse
            on any measure and better on one by more than chance.
          </p>
        </div>
        <button className="button" disabled={!!open || handler.role !== 'senior'} onClick={() => void start()}>
          Start a round
        </button>
      </header>
      {(error || versions.error || rounds.error) && <ErrorNote message={error || versions.error || rounds.error} />}

      <div className="columns">
        <div className="column">
          {current && (
            <Card title={`Current: version ${current.version}`} aside={<span className="muted">{current.model}</span>}>
              <Facts
                rows={[
                  ['Why', current.reason],
                  ['Approved by', current.approved_by ?? '–'],
                  ['Held-out runs', String(current.held_out.length)],
                  ['Held-out accuracy', percent(mean(current.held_out, 'accuracy'))],
                  ['Model cost a claim', current.held_out.length ? `$${mean(current.held_out, 'model_cost_per_claim_usd')?.toFixed(4)}` : '–'],
                ]}
              />
            </Card>
          )}
          {open && (
            <Card title={`Round ${open.id}`}>
              <p className={open.status === 'awaiting_approval' ? '' : 'working'}>{ROUND_STATUS[open.status]}</p>
            </Card>
          )}
          {open?.proposal && <Proposal round={open} handler={handler} onChange={refresh} />}
        </div>

        <div className="column">
          <Card title="Versions">
            <table className="table compact">
              <thead>
                <tr>
                  <th>#</th>
                  <th>Model</th>
                  <th>Status</th>
                  <th className="num">Held-out accuracy</th>
                  <th className="num">Cost a claim</th>
                </tr>
              </thead>
              <tbody>
                {versions.data?.map((version) => (
                  <tr key={version.version} title={version.reason}>
                    <td>{version.version}</td>
                    <td className="muted">{version.model}</td>
                    <td>{humanise(version.status)}</td>
                    <td className="num">{percent(mean(version.held_out, 'accuracy'))}</td>
                    <td className="num">{version.held_out.length ? `$${mean(version.held_out, 'model_cost_per_claim_usd')?.toFixed(4)}` : '–'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Card>
          <Card title="Rounds">
            {rounds.data?.length === 0 && <p className="muted">No rounds yet.</p>}
            <ul className="timeline">
              {rounds.data
                ?.filter((round) => round.status === 'finished')
                .map((round) => (
                  <li key={round.id}>
                    <span className="when">{round.id}</span>
                    <span>
                      <strong>{humanise(round.outcome ?? 'finished')}</strong>
                      {round.version && ` version ${round.version}`}
                      {round.verdict?.reasons && `: ${round.verdict.reasons.join('; ')}`}
                      {round.cost_usd && <span className="muted"> ({money(round.cost_usd)} spent)</span>}
                    </span>
                  </li>
                ))}
            </ul>
          </Card>
        </div>
      </div>
    </main>
  )
}
