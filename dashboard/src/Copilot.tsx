import { useEffect, useRef, useState, type FormEvent } from 'react'
import { api, type CopilotReply, type CopilotTurn, type Handler } from './api'
import { ErrorNote } from './components'
import { humanise } from './format'

interface Turn extends CopilotTurn {
  tools?: string[]
}

export function Copilot({ handler, onClose }: { handler: Handler; onClose: () => void }) {
  const key = `claimhound.copilot.${handler.id}`
  const [thread, setThread] = useState(() => localStorage.getItem(key))
  const [turns, setTurns] = useState<Turn[]>([])
  const [pending, setPending] = useState<CopilotReply['pending']>(null)
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const end = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!thread) return
    api
      .conversation(thread)
      .then((history) => {
        setTurns(history.turns)
        setPending(history.pending)
      })
      .catch(() => {
        localStorage.removeItem(key)
        setThread(null)
      })
  }, [thread, key])

  useEffect(() => end.current?.scrollIntoView({ behavior: 'smooth' }), [turns, pending])

  const heard = (reply: CopilotReply) => {
    if (reply.reply || reply.tools.length) setTurns((all) => [...all, { role: 'copilot', text: reply.reply, tools: reply.tools }])
    setPending(reply.pending)
  }

  const run = async (work: () => Promise<void>) => {
    setBusy(true)
    setError('')
    try {
      await work()
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure))
    } finally {
      setBusy(false)
    }
  }

  const send = (event: FormEvent) => {
    event.preventDefault()
    const message = text.trim()
    if (!message) return
    setText('')
    setTurns((all) => [...all, { role: 'handler', text: message }])
    void run(async () => {
      let id = thread
      if (!id) {
        id = (await api.newConversation()).thread_id
        localStorage.setItem(key, id)
        setThread(id)
      }
      heard(await api.talk(id, message))
    })
  }

  const answer = (confirmed: boolean) =>
    void run(async () => {
      if (thread) heard(await api.confirm(thread, confirmed))
    })

  const restart = () => {
    localStorage.removeItem(key)
    setThread(null)
    setTurns([])
    setPending(null)
  }

  return (
    <aside className="copilot" aria-label="Copilot">
      <header>
        <strong>Copilot</strong>
        <span className="muted small">acts as {handler.name}</span>
        <button className="link" onClick={restart}>New chat</button>
        <button className="link" onClick={onClose} aria-label="Close the Copilot">✕</button>
      </header>
      <div className="turns">
        {turns.length === 0 && (
          <p className="muted small">
            Ask about the queue, a claim or the latest evaluation, or ask it to assess claims, work the queue or sign off a payout.
            It asks you before anything moves money.
          </p>
        )}
        {turns.map((turn, index) => (
          <div key={index} className={`turn ${turn.role}`}>
            {turn.tools && turn.tools.length > 0 && (
              <div className="tools">{[...new Set(turn.tools)].map((tool) => <span key={tool}>{humanise(tool)}</span>)}</div>
            )}
            {turn.text && <p>{turn.text}</p>}
          </div>
        ))}
        {pending && (
          <div className="confirm">
            <p>{pending.question}</p>
            <div className="button-row">
              <button className="button small" disabled={busy} onClick={() => answer(true)}>Confirm</button>
              <button className="button small secondary" disabled={busy} onClick={() => answer(false)}>Cancel</button>
            </div>
          </div>
        )}
        {busy && <p className="muted working small">Working…</p>}
        {error && <ErrorNote message={error} />}
        <div ref={end} />
      </div>
      <form onSubmit={send}>
        <input value={text} onChange={(event) => setText(event.target.value)} placeholder="Ask the Copilot…" disabled={busy || !!pending} />
        <button className="button small" disabled={busy || !!pending || !text.trim()}>Send</button>
      </form>
    </aside>
  )
}
