import { useCallback, useEffect, useRef, useState } from 'react'

/** Load data now and again every `intervalMs`, so statuses change on screen as the agent works. */
export function usePolling<T>(load: () => Promise<T>, intervalMs: number) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState('')
  const loader = useRef(load)
  useEffect(() => {
    loader.current = load
  })

  const refresh = useCallback(async () => {
    try {
      setData(await loader.current())
      setError('')
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure))
    }
  }, [])

  useEffect(() => {
    const first = window.setTimeout(() => void refresh(), 0)
    const timer = window.setInterval(() => void refresh(), intervalMs)
    return () => {
      window.clearTimeout(first)
      window.clearInterval(timer)
    }
  }, [refresh, intervalMs])

  return { data, error, refresh }
}

/** The current hash route, e.g. "#/claims/CLM-2001". */
export function useRoute(): string {
  const [route, setRoute] = useState(window.location.hash || '#/')
  useEffect(() => {
    const onChange = () => setRoute(window.location.hash || '#/')
    window.addEventListener('hashchange', onChange)
    return () => window.removeEventListener('hashchange', onChange)
  }, [])
  return route
}
