# Roadmap

ClaimHound is built in phases, each one working, tested and committed before the next starts.

## Phase 1: the claim agent, payout engine and system of record ✅

- [x] Kibble Mutual's governed documents: policy wording, claims handbook, plan schedule, each with owner, source and review date
- [x] Payout engine: excess, co-payment by age, sub-limits and annual limit, explained step by step
- [x] Synthetic book of business: 104 claims across 28 scenarios in queue, eval and held-out sets, labelled by the payout engine
- [x] FastAPI system of record with money in integer cents, computed claim facts, quotes and validated decisions
- [x] Hand-written LangGraph claim graph: load, investigate with tools, structured decision, checks in code, record
- [x] The handbook's reason-code and clause table enforced by both the agent's checks and the backend
- [x] Tests for the engine, documents, backend and graph, with a scripted stand-in model, plus ruff, pyright and CI

## Phase 2: durable human sign-off ✅

- [x] `interrupt()` before any payout above the approval limit, with the graph checkpointed (SQLite locally, Postgres in production)
- [x] Sign off (the backend pays) or send back with a note (the agent decides again, using the note)
- [x] A paused claim survives a restart and resumes in a new process
- [x] The backend refuses to pay above the limit without a recorded sign-off
- [x] An agent service the backend calls to start runs and resume paused threads

## Phase 3: dashboard ✅

- [x] React, Vite and TypeScript dashboard: the queue, claim pages with the agent's steps and the quote breakdown
- [x] Sign-off and send-back from the claim page
- [x] Every decision keeps the agent's tool-by-tool trace for audit

## Phase 4: evals ✅

- [x] Evaluation runs on isolated copies of the eval and held-out sets
- [x] Measures: accuracy (decision and payout to the cent), decision accuracy, the business cost of mistakes, straight-through rate, cost and time per claim
- [x] An LLM judge grading each explanation against the label's reason and clause
- [x] Scoreboard and run pages on the dashboard
- [x] Results: 100% accuracy on both sets with Claude Haiku 5.5 ([docs/EVALS.md](EVALS.md))
- [ ] Harder, more varied scenarios, and run-to-run noise measured before comparing versions

## Phase 5: parallel dispatcher ✅

- [x] A dispatcher graph that fans the queue out to up to 25 claim agents at once with `Send` and `max_concurrency`
- [x] Each claim in its own durable thread, so a pause for sign-off doesn't hold up the batch
- [x] Dispatches tracked in the backend and started from the dashboard
- [x] Evaluation runs use the same dispatcher

## Phase 6: MCP context layer and memory ✅

- [x] The governed documents and plan schedule served by an MCP server, with provenance on every answer
- [x] The agent's document tools loaded over MCP (Streamable HTTP, in-process or stdio)
- [x] Per-customer memory of earlier claims: recalled as a tool, written after each decision

## Phase 7: security ✅

- [x] A model-based prompt-injection screen as the graph's first node: 3 of 3 caught, 0 false alarms on 101 claims
- [x] Handler sign-in with roles: only senior handlers can sign off above the limit
- [x] Least privilege: the agent's key reaches only the agent's routes; claim data needs a handler or the agent

## Phase 8: self-improvement ✅

- [x] Versioned agent configuration (instructions and model), with each version's reason, approver and held-out scores
- [x] An improver agent that proposes changes from an evaluation's misses, approved or rejected (with a note) by a senior handler
- [x] Keep or roll back on the held-out set, by rules about noise and tolerance, within a spending limit
- [ ] A live improvement round (needs about $1.50 of model calls)

## Phase 9: Copilot ✅

- [x] A sidebar agent for handlers that acts with the handler's own permissions, never the agent's key
- [x] Confirmation (`interrupt()`) before any sign-off or dispatch, and memory for each handler
- [x] Tested live: explained a decision, asked to confirm, paid it under the handler's name

## Phase 10: AWS

- [x] The agent, dispatcher, improver and Copilot on Amazon Bedrock AgentCore Runtime
- [x] AgentCore Gateway in front of the agent's six operations, with Cedar policies naming each tool and
  refusing any direct decision above the approval limit (tested live: denied)
- [x] The backend and dashboard on Lambda, Postgres on Supabase, secrets in Secrets Manager: one CDK
  stack with a deploy and teardown script ([docs/DEPLOY.md](DEPLOY.md))
- [x] Tested live: 26 of 28 queue claims correct, 2 left for a handler, 0 wrong
- Not used: AgentCore Memory. Customer memory stays in the system of record, reached through the
  Gateway like every other agent operation, so it's audited and policy-checked with the rest
