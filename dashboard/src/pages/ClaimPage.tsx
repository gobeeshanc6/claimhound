import { useState } from 'react'
import { api, type ClaimFile, type Handler, type TraceStep } from '../api'
import { Card, ErrorNote, Facts, StatusBadge } from '../components'
import { DECISION_LABELS, date, humanise, money } from '../format'
import { usePolling } from '../hooks'

export function ClaimPage({ id, handler }: { id: string; handler: Handler }) {
  const { data: claim, error, refresh } = usePolling(() => api.claim(id), 3000)

  if (error) return <main className="page"><ErrorNote message={error} /></main>
  if (!claim) return <main className="page"><p className="muted">Loading {id}…</p></main>

  return (
    <main className="page">
      <a className="back" href="#/">← Queue</a>
      <header className="page-header">
        <div>
          <h1>
            {claim.id} <StatusBadge status={claim.status} />
          </h1>
          <p className="muted">
            {claim.pet.name}, {claim.pet.breed.toLowerCase()} {claim.pet.species} · {claim.plan.name} ·{' '}
            {claim.customer.name}
          </p>
        </div>
        {claim.status === 'received' &&
          (reassessing(claim) ? (
            <span className="muted working">The agent is reassessing with the handler's note…</span>
          ) : (
            <AssessButton id={claim.id} onDone={refresh} />
          ))}
      </header>

      <div className="columns">
        <div className="column">
          <ClaimDetails claim={claim} />
        </div>
        <div className="column">
          <DecisionPanel claim={claim} handler={handler} onChange={refresh} />
          {claim.decision && claim.decision.trace.length > 0 && <Investigation steps={claim.decision.trace} />}
        </div>
      </div>
    </main>
  )
}

/** A handler sent the agent's proposal back, and the agent has not decided again yet. */
function reassessing(claim: ClaimFile): boolean {
  return claim.status === 'received' && claim.reviews.at(-1)?.action === 'send_back'
}

function AssessButton({ id, onDone }: { id: string; onDone: () => Promise<void> }) {
  const [state, setState] = useState<'idle' | 'working' | string>('idle')
  const start = async () => {
    setState('working')
    try {
      await api.assess(id)
      await onDone()
    } catch (failure) {
      setState(failure instanceof Error ? failure.message : String(failure))
    }
  }
  if (state === 'working') return <span className="muted working">The agent is assessing this claim…</span>
  return (
    <div>
      <button className="button" onClick={() => void start()}>Assess with the agent</button>
      {state !== 'idle' && <ErrorNote message={state} />}
    </div>
  )
}

function ClaimDetails({ claim }: { claim: ClaimFile }) {
  const quoted = new Map(claim.decision?.quote?.lines.map((line) => [line.line_no, line]))
  const facts = claim.facts
  const wrongPet = claim.invoice_pet_name !== claim.pet.name
  return (
    <>
      <Card title="Claim">
        <Facts
          rows={[
            ['Policy', `${claim.policy.id} · ${claim.plan.name} since ${date(claim.policy.start_date)}${claim.policy.end_date ? ` · ${claim.policy.status} ${date(claim.policy.end_date)}` : ''}`],
            ['Treated', `${date(claim.treatment_date)} at ${claim.practice}`],
            ['Submitted', `${date(claim.submitted_date)} (${facts.days_from_treatment_to_submission} days later)`],
            ['Invoice', `${claim.invoice_number}, dated ${date(claim.invoice_date)}`],
            ['Invoice is for', wrongPet ? <strong className="warn">{claim.invoice_pet_name}</strong> : claim.invoice_pet_name],
          ]}
        />
      </Card>

      <Card title="Invoice">
        <table className="table compact">
          <thead>
            <tr>
              <th>#</th>
              <th>Item</th>
              {quoted.size > 0 && <th>Classified as</th>}
              <th className="num">Amount</th>
            </tr>
          </thead>
          <tbody>
            {claim.lines.map((line) => {
              const q = quoted.get(line.line_no)
              return (
                <tr key={line.line_no} className={q && !q.covered ? 'struck' : undefined}>
                  <td>{line.line_no}</td>
                  <td>{line.description}</td>
                  {quoted.size > 0 && <td>{q ? `${humanise(q.category)}${q.covered ? '' : ' (not covered)'}` : ''}</td>}
                  <td className="num">{money(line.amount)}</td>
                </tr>
              )
            })}
            <tr className="total">
              <td colSpan={quoted.size > 0 ? 3 : 2}>Total</td>
              <td className="num">{money(facts.invoice_total)}</td>
            </tr>
          </tbody>
        </table>
      </Card>

      <Card title="Vet's notes">
        <p className="prose">{claim.vet_notes}</p>
      </Card>
      <Card title="Owner's statement">
        <p className="prose">{claim.owner_statement}</p>
      </Card>

      <Card title="Clinical history">
        {!claim.history_supplied && <p className="warn">Not supplied with this claim.</p>}
        {claim.history_supplied && (
          <ul className="timeline">
            {claim.history.map((entry, index) => (
              <li key={index}>
                <span className="when">{date(entry.date)}</span>
                <span>{entry.note}</span>
              </li>
            ))}
          </ul>
        )}
      </Card>

      <Card title="What we remember about this customer">
        {claim.memories.length === 0 ? (
          <p className="muted">No earlier claims.</p>
        ) : (
          <ul className="memories">
            {claim.memories.map((memory, index) => (
              <li key={index}>{memory.text}</li>
            ))}
          </ul>
        )}
      </Card>

      <Card title="Worked out in code">
        <Facts
          rows={[
            ['Pet’s age at treatment', `${facts.pet_age_years_at_treatment} years`],
            ['Policy in force that day', facts.policy_in_force_on_treatment_date ? 'Yes' : <strong className="warn">No</strong>],
            ['Days in force at treatment', facts.days_policy_in_force_at_treatment],
            ['Paid this policy year', money(facts.paid_this_policy_year)],
            ['Annual limit left', money(facts.annual_limit_remaining)],
            ...Object.entries(facts.sublimit_remaining).map(
              ([category, left]) => [`${humanise(category)} sub-limit left`, money(left)] as [string, string],
            ),
          ]}
        />
      </Card>
    </>
  )
}

function DecisionPanel({ claim, handler, onChange }: { claim: ClaimFile; handler: Handler; onChange: () => Promise<void> }) {
  const decision = claim.decision
  if (!decision) {
    return (
      <Card title="Decision">
        <p className="muted">Not assessed yet.</p>
      </Card>
    )
  }
  return (
    <>
      <Card title={claim.status === 'received' ? 'Proposal sent back' : 'Decision'} aside={<span className={`decision decision-${decision.decision}`}>{DECISION_LABELS[decision.decision]}</span>}>
        <p className="payout">{money(decision.payout)}</p>
        <Facts
          rows={[
            ['Reason', humanise(decision.reason_code)],
            ['Policy wording', `Clause ${decision.clause}`],
            ['Decided by', decision.decided_by === 'agent' ? 'Claim agent' : decision.decided_by],
          ]}
        />
        <p className="prose rationale">{decision.rationale}</p>
        {decision.quote && (
          <details className="breakdown" open={claim.status === 'awaiting_sign_off'}>
            <summary>How the payout was worked out</summary>
            <ol>
              {decision.quote.steps.map((step, index) => (
                <li key={index}>{step}</li>
              ))}
            </ol>
          </details>
        )}
      </Card>
      {claim.status === 'awaiting_sign_off' && <ReviewForm claim={claim} handler={handler} onChange={onChange} />}
      {claim.reviews.length > 0 && (
        <Card title="Reviews">
          <ul className="timeline">
            {claim.reviews.map((review, index) => (
              <li key={index}>
                <span className="when">{review.action === 'sign_off' ? 'Signed off' : 'Sent back'}</span>
                <span>
                  {review.handler}
                  {review.note && <>: “{review.note}”</>}
                </span>
              </li>
            ))}
          </ul>
        </Card>
      )}
    </>
  )
}

function ReviewForm({ claim, handler, onChange }: { claim: ClaimFile; handler: Handler; onChange: () => Promise<void> }) {
  const [note, setNote] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const act = async (action: 'sign-off' | 'send-back') => {
    setBusy(true)
    setError('')
    try {
      if (action === 'sign-off') await api.signOff(claim.id, note)
      else await api.sendBack(claim.id, note)
      setNote('')
      await onChange()
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card title="Your sign-off">
      <p className="muted">
        This payout is above the {money(claim.facts.approval_limit)} approval limit, so it waits for a handler. Sign it off to pay it, or send it back to the agent with a note saying what to look at again.
      </p>
      <label className="field">
        Note
        <textarea value={note} onChange={(event) => setNote(event.target.value)} rows={3} placeholder="Needed to send it back; optional to sign off" />
      </label>
      <div className="button-row">
        <button
          className="button"
          disabled={busy || handler.role !== 'senior'}
          title={handler.role !== 'senior' ? 'Only senior handlers can sign off payouts above the limit' : undefined}
          onClick={() => void act('sign-off')}
        >
          Sign off and pay {money(claim.decision?.payout ?? 0)}
        </button>
        <button className="button secondary" disabled={busy} onClick={() => void act('send-back')}>
          Send back
        </button>
      </div>
      {handler.role !== 'senior' && (
        <p className="muted small">Only a senior handler can sign off a payout above the limit; you can send it back.</p>
      )}
      {error && <ErrorNote message={error} />}
    </Card>
  )
}

const TOOL_NAMES: Record<string, string> = {
  search_policy_documents: 'Searched the documents',
  read_policy_section: 'Read a section',
  get_plan: 'Read the plan schedule',
  list_documents: 'Listed the governed documents',
  quote_payout: 'Asked for a payout quote',
  recall_customer_history: "Recalled the customer's earlier claims",
}

function describe(step: TraceStep): string {
  if (step.tool === 'search_policy_documents') return `“${String(step.args.query)}”`
  if (step.tool === 'read_policy_section') return `${humanise(String(step.args.document))} ${String(step.args.section)}`
  if (step.tool === 'quote_payout') return `${(step.args.lines as unknown[] | undefined)?.length ?? 0} lines classified`
  if (step.tool === 'get_plan') return String(step.args.plan_id)
  return ''
}

function Investigation({ steps }: { steps: TraceStep[] }) {
  return (
    <Card title="The agent's investigation">
      <ol className="trace">
        {steps.map((step, index) => (
          <li key={index} className={step.error ? 'failed' : undefined}>
            <details>
              <summary>
                <strong>{TOOL_NAMES[step.tool] ?? step.tool}</strong> {describe(step)}
                {step.error && <span className="warn"> (refused)</span>}
              </summary>
              <pre>{step.result}</pre>
            </details>
          </li>
        ))}
      </ol>
    </Card>
  )
}
