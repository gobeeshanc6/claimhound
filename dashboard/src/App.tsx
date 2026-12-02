import { useEffect, useState } from 'react'
import { api, session, type Handler } from './api'
import { Copilot } from './Copilot'
import { useRoute } from './hooks'
import { ClaimPage } from './pages/ClaimPage'
import { EvalRunPage } from './pages/EvalRunPage'
import { EvalsPage } from './pages/EvalsPage'
import { ImprovementPage } from './pages/ImprovementPage'
import { QueuePage } from './pages/QueuePage'
import { SignInPage } from './pages/SignInPage'

export default function App() {
  const route = useRoute()
  const [handler, setHandler] = useState<Handler | null>(null)
  const [checked, setChecked] = useState(!session.token())
  const [copilotOpen, setCopilotOpen] = useState(false)

  useEffect(() => {
    const signedOut = () => setHandler(null)
    window.addEventListener('signed-out', signedOut)
    if (session.token()) {
      api
        .me()
        .then(setHandler)
        .catch(() => session.clear())
        .finally(() => setChecked(true))
    }
    return () => window.removeEventListener('signed-out', signedOut)
  }, [])

  if (!checked) return null
  if (!handler) return <SignInPage onSignedIn={setHandler} />

  const claim = route.match(/^#\/claims\/([\w-]+)$/)
  const evalRun = route.match(/^#\/evals\/([\w-]+)$/)
  const page = claim ? (
    <ClaimPage key={claim[1]} id={claim[1]} handler={handler} />
  ) : evalRun ? (
    <EvalRunPage key={evalRun[1]} id={evalRun[1]} />
  ) : route.startsWith('#/evals') ? (
    <EvalsPage />
  ) : route.startsWith('#/improvement') ? (
    <ImprovementPage handler={handler} />
  ) : (
    <QueuePage />
  )

  return (
    <>
      <header className="topbar">
        <a href="#/" className="brand">
          <img src="/favicon.svg" alt="" width={26} height={26} />
          ClaimHound <span className="muted">· Kibble Mutual claims</span>
        </a>
        <nav className="nav">
          <a href="#/" className={route === '#/' || route.startsWith('#/claims') ? 'active' : ''}>Queue</a>
          <a href="#/evals" className={route.startsWith('#/evals') ? 'active' : ''}>Evaluations</a>
          <a href="#/improvement" className={route.startsWith('#/improvement') ? 'active' : ''}>Improvement</a>
        </nav>
        <div className="who">
          <button className={copilotOpen ? 'button small' : 'button small secondary'} onClick={() => setCopilotOpen((open) => !open)}>
            Copilot
          </button>
          <span>
            {handler.name} <span className="muted">· {handler.role === 'senior' ? 'Senior handler' : 'Handler'}</span>
          </span>
          <button className="button small secondary" onClick={() => session.clear()}>
            Sign out
          </button>
        </div>
      </header>
      <div className={copilotOpen ? 'with-copilot' : undefined}>{page}</div>
      {copilotOpen && <Copilot handler={handler} onClose={() => setCopilotOpen(false)} />}
    </>
  )
}
