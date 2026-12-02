// The backend's API, typed to match claimhound/backend/schemas.py.

export type ClaimStatus = 'received' | 'approved' | 'awaiting_sign_off' | 'declined' | 'referred'
export type Decision = 'approve' | 'decline' | 'refer'

export interface ClaimSummary {
  id: string
  set_name: string
  status: ClaimStatus
  customer_name: string
  pet_name: string
  species: string
  plan_id: string
  treatment_date: string
  submitted_date: string
  invoice_total: string
}

export interface InvoiceLine {
  line_no: number
  description: string
  amount: string
}

export interface QuotedLine extends InvoiceLine {
  category: string
  covered: boolean
  note: string
}

export interface Payout {
  plan_id: string
  lines: QuotedLine[]
  claimed_total: string
  accepted_total: string
  excess: string
  co_payment_percent: string
  co_payment: string
  annual_limit_remaining: string
  payout: string
  steps: string[]
}

export interface TraceStep {
  tool: string
  args: Record<string, unknown>
  result: string
  error: boolean
}

export interface DecisionRecord {
  decision: Decision
  payout: string
  quote_id: string | null
  reason_code: string
  clause: string
  rationale: string
  decided_by: string
  trace: TraceStep[]
  quote: Payout | null
}

export interface Review {
  action: 'sign_off' | 'send_back'
  handler: string
  note: string
  created_at: string | null
}

export interface Plan {
  id: string
  name: string
  annual_limit: string
  excess: string
  covers: string[]
  sublimits: Record<string, string>
  co_payment: { from_age: number; percent: string } | null
}

export interface ClaimFacts {
  pet_age_years_at_treatment: number
  policy_in_force_on_treatment_date: boolean
  days_policy_in_force_at_treatment: number
  days_from_treatment_to_submission: number
  claim_time_limit_days: number
  paid_this_policy_year: string
  annual_limit_remaining: string
  sublimit_remaining: Record<string, string>
  invoice_total: string
  approval_limit: string
}

export interface ClaimFile {
  id: string
  status: ClaimStatus
  submitted_date: string
  treatment_date: string
  practice: string
  invoice_number: string
  invoice_date: string
  invoice_pet_name: string
  vet_notes: string
  owner_statement: string
  lines: InvoiceLine[]
  customer: { id: string; name: string; email: string }
  pet: { id: string; name: string; species: string; breed: string; sex: string; date_of_birth: string }
  policy: { id: string; plan_id: string; start_date: string; status: string; end_date: string | null }
  plan: Plan
  history_supplied: boolean
  history: { date: string; practice: string; note: string }[]
  facts: ClaimFacts
  decision: DecisionRecord | null
  reviews: Review[]
  agent_thread_id: string | null
  memories: { text: string; claim_id: string | null; created_at: string | null }[]
}

export interface EvalMetrics {
  claims: number
  accuracy: number
  decision_accuracy: number
  reason_accuracy: number
  clause_accuracy: number
  cost_of_mistakes: string
  cost_of_mistakes_per_claim: string
  straight_through_rate: number
  judge_grade: number | null
  model_cost_usd: string
  model_cost_per_claim_usd: string
  seconds_per_claim: number
}

export interface EvalOutcome {
  decision: string | null
  payout: string
  reason_code: string | null
  clause: string | null
}

export interface EvalItem {
  claim_id: string
  source_id: string
  expected?: EvalOutcome & { reason: string }
  actual?: EvalOutcome & { rationale: string }
  correct?: boolean
  reason_correct?: boolean
  cost_of_mistake?: string
  mistake?: string | null
  judge?: { grade: number; same_grounds: boolean; reasoning: string } | null
  seconds?: number
  cost_usd?: string
  error?: string | null
}

export interface EvalRun {
  id: string
  set_name: string
  model: string
  status: 'running' | 'finished'
  claims: number
  metrics: EvalMetrics | null
  started_at: string | null
  finished_at: string | null
  items: EvalItem[]
}

export interface Dispatch {
  id: string
  requested_by: string
  max_agents: number
  claims: number
  status: 'running' | 'finished'
  summary: { claims?: number; statuses?: Record<string, number>; error?: string } | null
  started_at: string | null
  finished_at: string | null
}

export interface Handler {
  id: string
  name: string
  email: string
  role: 'handler' | 'senior'
}

export interface AgentConfig {
  version: number
  instructions: string
  model: string
  status: 'current' | 'proposed' | 'rejected' | 'rolled_back' | 'superseded'
  reason: string
  proposed_by: string
  approved_by: string | null
  verdict: { keep: boolean; reasons: string[] } | null
  created_at: string | null
  diff: string
  held_out: EvalMetrics[]
}

export interface Round {
  id: string
  status: 'running' | 'awaiting_approval' | 'evaluating' | 'finished'
  started_by: string
  version: number | null
  notes: string[]
  outcome: 'kept' | 'rolled_back' | 'rejected' | 'failed' | null
  verdict: { keep: boolean; reasons: string[] } | null
  cost_usd: string | null
  started_at: string | null
  finished_at: string | null
  proposal: AgentConfig | null
}

export interface CopilotReply {
  reply: string
  tools: string[]
  pending: { action: string; question: string; claim_id?: string } | null
}

export interface CopilotTurn {
  role: 'handler' | 'copilot'
  text: string
}

export class ApiError extends Error {}

const TOKEN = 'claimhound.token'

export const session = {
  token: () => localStorage.getItem(TOKEN),
  save: (token: string) => localStorage.setItem(TOKEN, token),
  clear: () => {
    localStorage.removeItem(TOKEN)
    window.dispatchEvent(new Event('signed-out'))
  },
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const token = session.token()
  const response = await fetch(path, {
    ...init,
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...init?.headers,
    },
  })
  if (response.status === 401 && token) session.clear() // expired or revoked: sign in again
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new ApiError(typeof body.detail === 'string' ? body.detail : `${response.status} ${response.statusText}`)
  }
  return response.json() as Promise<T>
}

export const api = {
  signIn: (email: string, password: string) =>
    request<{ token: string; handler: Handler }>('/api/auth/sign-in', {
      method: 'POST',
      body: JSON.stringify({ email, password }),
    }),
  me: () => request<Handler>('/api/auth/me'),
  claims: (status?: ClaimStatus) =>
    request<ClaimSummary[]>(`/api/claims${status ? `?status=${status}` : ''}`),
  claim: (id: string) => request<ClaimFile>(`/api/claims/${id}`),
  assess: (id: string) => request<{ thread_id: string }>(`/api/claims/${id}/assess`, { method: 'POST' }),
  signOff: (id: string, note: string) =>
    request(`/api/claims/${id}/sign-off`, { method: 'POST', body: JSON.stringify({ note }) }),
  dispatches: () => request<Dispatch[]>('/api/dispatches'),
  dispatch: (maxAgents: number) =>
    request<Dispatch>('/api/dispatches', { method: 'POST', body: JSON.stringify({ max_agents: maxAgents }) }),
  newConversation: () => request<{ thread_id: string }>('/api/copilot/threads', { method: 'POST' }),
  conversation: (thread: string) =>
    request<{ turns: CopilotTurn[]; pending: CopilotReply['pending'] }>(`/api/copilot/threads/${thread}`),
  talk: (thread: string, text: string) =>
    request<CopilotReply>(`/api/copilot/threads/${thread}/messages`, { method: 'POST', body: JSON.stringify({ text }) }),
  confirm: (thread: string, confirmed: boolean) =>
    request<CopilotReply>(`/api/copilot/threads/${thread}/confirm`, { method: 'POST', body: JSON.stringify({ confirmed }) }),
  versions: () => request<AgentConfig[]>('/api/config/versions'),
  rounds: () => request<Round[]>('/api/improvement/rounds'),
  startRound: () => request<Round>('/api/improvement/rounds', { method: 'POST' }),
  reviewRound: (id: string, approve: boolean, note: string) =>
    request<Round>(`/api/improvement/rounds/${id}/review`, { method: 'POST', body: JSON.stringify({ approve, note }) }),
  evals: () => request<EvalRun[]>('/api/evals'),
  evalRun: (id: string) => request<EvalRun>(`/api/evals/${id}`),
  sendBack: (id: string, note: string) =>
    request(`/api/claims/${id}/send-back`, { method: 'POST', body: JSON.stringify({ note }) }),
}
