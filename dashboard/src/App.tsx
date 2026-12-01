import { useEffect, useState } from 'react'
import { useRoute } from './hooks'
import { ClaimPage } from './pages/ClaimPage'
import { EvalRunPage } from './pages/EvalRunPage'
import { EvalsPage } from './pages/EvalsPage'
import { QueuePage } from './pages/QueuePage'

// Until handlers sign in (phase 7), the dashboard asks who is reviewing.
const HANDLERS = ['Priya Rahman', 'Ben Okafor', 'Hana Mensah']

export default function App() {
  const route = useRoute()
  const [handler, setHandler] = useState(() => localStorage.getItem('handler') ?? HANDLERS[0])
  useEffect(() => localStorage.setItem('handler', handler), [handler])

  const claim = route.match(/^#\/claims\/([\w-]+)$/)
  const evalRun = route.match(/^#\/evals\/([\w-]+)$/)
  const page = claim ? (
    <ClaimPage key={claim[1]} id={claim[1]} handler={handler} />
  ) : evalRun ? (
    <EvalRunPage key={evalRun[1]} id={evalRun[1]} />
  ) : route.startsWith('#/evals') ? (
    <EvalsPage />
  ) : (
    <QueuePage handler={handler} />
  )

  return (
    <>
      <header className="topbar">
        <a href="#/" className="brand">
          <img src="/favicon.svg" alt="" width={26} height={26} />
          ClaimHound <span className="muted">· Kibble Mutual claims</span>
        </a>
        <nav className="nav">
          <a href="#/" className={route.startsWith('#/evals') ? '' : 'active'}>Queue</a>
          <a href="#/evals" className={route.startsWith('#/evals') ? 'active' : ''}>Evaluations</a>
        </nav>
        <label className="handler">
          Reviewing as
          <select value={handler} onChange={(event) => setHandler(event.target.value)}>
            {HANDLERS.map((name) => (
              <option key={name}>{name}</option>
            ))}
          </select>
        </label>
      </header>
      {page}
    </>
  )
}
