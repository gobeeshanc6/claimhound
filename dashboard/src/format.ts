import type { ClaimStatus, Decision } from './api'

const dollars = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' })
const day = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })

export function money(amount: string | number): string {
  return dollars.format(Number(amount))
}

export function date(iso: string): string {
  return day.format(new Date(`${iso}T00:00:00`))
}

export const STATUS_LABELS: Record<ClaimStatus, string> = {
  received: 'To assess',
  awaiting_sign_off: 'Awaiting sign-off',
  approved: 'Approved',
  declined: 'Declined',
  referred: 'Referred',
}

export const DECISION_LABELS: Record<Decision, string> = {
  approve: 'Approve',
  decline: 'Decline',
  refer: 'Refer',
}

export function humanise(code: string): string {
  const text = code.replaceAll('_', ' ')
  return text.charAt(0).toUpperCase() + text.slice(1)
}

export function percent(share: number | null | undefined): string {
  return share == null ? '–' : `${(share * 100).toFixed(1)}%`
}

export function setName(name: string): string {
  return name === 'held_out' ? 'Held-out' : 'Eval'
}
