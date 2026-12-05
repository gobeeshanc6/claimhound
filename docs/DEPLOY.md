# ClaimHound on AWS

One AWS CDK stack ([deploy/aws/cdk](../deploy/aws/cdk/lib/claimhound-stack.ts)) and one script
([deploy/aws/deploy.py](../deploy/aws/deploy.py)) put ClaimHound on AWS, and take it down again.

```
handler's browser ──HTTPS──▶ Lambda: backend + dashboard ──invoke (IAM)──▶ AgentCore Runtime: agent service
                                 ▲              ▲                               │                 │
                                 │              └── queue, evals, reports ──────┘                 │
                                 │                  (agent key)                                   │ MCP, SigV4
                                 └── agent key (Bearer) ── AgentCore Gateway ◀────────────────────┘
                                                           6 tools, Cedar policies

Lambda and Runtime ──▶ Postgres on Supabase: claims, decisions, payments, memories, agent checkpoints
```

- **Backend and dashboard**: one Lambda function (Python 3.12, arm64) behind a Function URL. Mangum
  adapts the FastAPI app, which also serves the built React dashboard.
- **Agent service**: AgentCore Runtime runs the same operations as the local agent service
  ([operations.py](../claimhound/agent/operations.py)) behind one `/invocations` entrypoint that names
  an action. Long work (assessing a claim, working the queue, an improvement round) runs on threads
  registered as async tasks, so the session reports `HealthyBusy` and stays alive until it's done.
  Each claim run gets its own microVM session. A Copilot conversation keeps one session per thread.
- **Gateway**: the claim agent's six operations (`getClaim`, `quotePayout`, `recordDecision`,
  `requestSignOff`, `recallCustomer`, `rememberCustomer`) are served as MCP tools from the backend's
  OpenAPI document. The agent signs its calls with the Runtime's IAM role. The Gateway adds the agent's
  API key, held by AgentCore Identity and read from Secrets Manager at deploy time, so the key never
  appears in a template.
- **Cedar policies** (enforce mode, deny by default): a `permit` naming each of the six tools on this
  Gateway, and a `forbid` on any `recordDecision` stating a payout above $1,000. That makes three
  independent checks on the approval limit: the agent's own `check` node, the backend, and the Gateway.
- **Secrets**: one Secrets Manager secret (`claimhound/app`) that both the Lambda and the Runtime load
  at start-up. Runtime and Lambda environment variables hold only names and URLs.
- **Database**: Postgres on Supabase, through the IPv4 session pooler (LangGraph's checkpointer prepares
  statements, which transaction-mode poolers can't keep). ClaimHound has its own role and schema, out
  of the `public` schema that Supabase's Data API exposes.

## Deploying

Needs the AWS CLI with credentials (the scoped policy is in
[deploy/aws/iam-policy.json](../deploy/aws/iam-policy.json)), Node 20+, uv, and in `.env`:
`AWS_DATABASE_URL`, `OPENROUTER_API_KEY`, `CLAIMHOUND_API_KEY` and `CLAIMHOUND_SECRET`.

```bash
uv run python deploy/aws/deploy.py all        # secret, build, deploy, seed, smoke
uv run python deploy/aws/deploy.py teardown   # the stack, the runtime's logs and the secret
```

`build` installs the locked dependencies once for arm64 Linux and assembles two bundles (about 170 MB
each). `deploy` bootstraps CDK if needed and deploys the stack. `seed` creates the checkpoint tables and
loads the book of business. The deployed handlers' password is generated into `.env` as
`AWS_HANDLER_PASSWORD`, never the local default.

## Tested live (5 December 2026)

All on the deployed stack, with Claude Haiku 5.5 through OpenRouter:

| What | Result |
|---|---|
| Queue of 28 claims (8 agents in parallel on one Runtime session for 25 of them) | 26 correct (decision and payout to the cent), 2 left for a handler, 0 wrong |
| Dispatch of 25 claims | 1 min 54 s |
| Over-limit approvals | both sent to `requestSignOff`, none paid directly |
| Direct `recordDecision` of a $3,738.04 approval through the Gateway | denied by the Cedar policy before reaching the backend |
| Senior sign-off on the dashboard API | resumed the paused run from its Postgres checkpoint in a new Runtime session and paid it |
| Copilot question about the queue | answered from live data in 11 s |
| Model spend for all of the above | $0.26 |

The two claims left for a handler are the agent's safety net working: after three attempts at a decision
the backend wouldn't accept, the graph stops and leaves the claim in the queue rather than guess.

## What the first deploys taught

Each of these failed a deploy or a live run. Each is now fixed in code, most with a test:

- **API-key credentials need a header prefix.** AgentCore Identity won't send a bare key, so the
  Gateway sends `Authorization: Bearer <key>` and the backend accepts the agent's key that way too.
- **The Gateway validates OpenAPI 3.0 strictly.** FastAPI emits 3.1 (`anyOf` with `null`, and
  `propertyNames` for dicts keyed by an enum). The exporter rewrites to 3.0, and a test checks every
  schema keyword.
- **AgentCore refuses an overly permissive `permit`.** One covering every action would also cover tools
  added later, so the policy names each tool on this Gateway.
- **Cedar types the tool input from the schema.** Enum fields become entity types, not strings, and
  optional fields need `has` guards. The Gateway flattens a request body into the tool's arguments, so
  the payout is `context.input.payout_cents`.
- **Migrations don't belong in cold starts.** Three claims sent at once started three Runtime sessions,
  each running LangGraph's checkpoint migrations, and their `CREATE INDEX CONCURRENTLY` steps waited on
  one another until the statement timeout. Migrations now run once, as a deploy step.
- **A policy denial isn't a tool error.** The Gateway answers with an MCP protocol error, which the
  agent's client now turns into the same refusal as a backend rejection.
- **The stack had a dependency cycle**: the backend needs the Runtime's ARN, and the Runtime needs the
  backend's URL. The Runtime's ARN goes through an SSM parameter instead.

## What it costs

Idle, close to nothing: Lambda and AgentCore Runtime bill only while working, and the secret is about
$0.40 a month. Model calls run about a cent a claim with Haiku. Supabase's free plan holds the data.
