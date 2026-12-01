import { useState, type FormEvent } from 'react'
import { api, session, type Handler } from '../api'
import { ErrorNote } from '../components'

export function SignInPage({ onSignedIn }: { onSignedIn: (handler: Handler) => void }) {
  const [email, setEmail] = useState('priya.rahman@kibblemutual.example')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      const signedIn = await api.signIn(email, password)
      session.save(signedIn.token)
      onSignedIn(signedIn.handler)
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure))
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="page sign-in">
      <form className="card" onSubmit={(event) => void submit(event)}>
        <h1>Sign in</h1>
        <p className="muted">Kibble Mutual claims handlers only.</p>
        <label className="field">
          Email
          <input type="email" value={email} onChange={(event) => setEmail(event.target.value)} autoComplete="username" required />
        </label>
        <label className="field">
          Password
          <input type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="current-password" required />
        </label>
        <button className="button" disabled={busy}>
          Sign in
        </button>
        {error && <ErrorNote message={error} />}
        <p className="muted small">
          Demo handlers: priya.rahman@ (senior, can sign off large payouts), ben.okafor@ and hana.mensah@
          kibblemutual.example, with the password set in <code>CLAIMHOUND_HANDLER_PASSWORD</code>.
        </p>
      </form>
    </main>
  )
}
