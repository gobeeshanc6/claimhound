import * as fs from 'fs';
import * as path from 'path';
import { CfnOutput, Duration, Fn, RemovalPolicy, SecretValue, Stack, StackProps } from 'aws-cdk-lib';
import * as agentcore from 'aws-cdk-lib/aws-bedrockagentcore';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as secretsmanager from 'aws-cdk-lib/aws-secretsmanager';
import * as ssm from 'aws-cdk-lib/aws-ssm';
import { Construct } from 'constructs';

/** Built by `deploy.py build`: the two code bundles and the agent API's OpenAPI document. */
const BUILD = path.resolve(__dirname, '../../../../build');
/** Created by `deploy.py secret`, so no secret value ever appears in a template. */
const SECRET_NAME = 'claimhound/app';
/** The Gateway target; its tools are named `claimhound-api___<operationId>`. */
const TARGET = 'claimhound-api';
/** The operations the backend tags for the agent (see claimhound/backend/openapi.py). */
const AGENT_OPERATIONS = [
  'getClaim', 'recallCustomer', 'rememberCustomer', 'quotePayout', 'recordDecision', 'requestSignOff',
];
/** Where the stack leaves the agent runtime's ARN for the backend. */
const RUNTIME_PARAMETER = '/claimhound/agent-runtime-arn';
/** Approvals above this need a senior handler's sign-off (in cents, as the API states payouts). */
const APPROVAL_LIMIT_CENTS = 100_000;

/**
 * ClaimHound on AWS.
 *
 * - The backend and dashboard: one Lambda function behind a Function URL, its secrets from Secrets Manager.
 * - The agent service (claim agent, dispatcher, improver, Copilot): Amazon Bedrock AgentCore Runtime.
 * - The claim agent's six operations: served as MCP tools by an AgentCore Gateway, which signs into
 *   the backend with an API key from AgentCore Identity and checks every call against Cedar policies.
 */
export class ClaimHoundStack extends Stack {
  constructor(scope: Construct, id: string, props?: StackProps) {
    super(scope, id, props);
    const secret = secretsmanager.Secret.fromSecretNameV2(this, 'AppSecret', SECRET_NAME);

    // The backend and dashboard.
    const backend = new lambda.Function(this, 'Backend', {
      functionName: 'claimhound-backend',
      description: 'ClaimHound backend API and handler dashboard',
      runtime: lambda.Runtime.PYTHON_3_12,
      architecture: lambda.Architecture.ARM_64,
      code: lambda.Code.fromAsset(path.join(BUILD, 'backend')),
      handler: 'claimhound.backend.lambda_handler.handler',
      memorySize: 1024,
      timeout: Duration.minutes(5), // grading an evaluation run calls the judge for every claim
      logGroup: new logs.LogGroup(this, 'BackendLogs', {
        logGroupName: '/aws/lambda/claimhound-backend',
        retention: logs.RetentionDays.ONE_WEEK,
        removalPolicy: RemovalPolicy.DESTROY,
      }),
      environment: { CLAIMHOUND_SECRETS: SECRET_NAME },
    });
    secret.grantRead(backend);
    const site = backend.addFunctionUrl({ authType: lambda.FunctionUrlAuthType.NONE });
    const apiUrl = `https://${Fn.select(2, Fn.split('/', site.url))}`; // without the trailing slash

    // Cedar policies, checked by the Gateway before every tool call. Without a permit, all is denied.
    const policies = new agentcore.PolicyEngine(this, 'Policies', {
      policyEngineName: 'claimhound_policies',
      description: 'What the claim agent may do through the Gateway',
    });

    const gateway = new agentcore.Gateway(this, 'Gateway', {
      gatewayName: 'claimhound-gateway',
      description: "The claim agent's operations on the claims system, as MCP tools",
      authorizerConfiguration: agentcore.GatewayAuthorizer.usingAwsIam(),
      policyEngineConfiguration: { policyEngine: policies, mode: agentcore.PolicyEngineMode.ENFORCE },
    });

    // The agent's API key, kept by AgentCore Identity and read from the app's secret at deploy time.
    const apiKey = new agentcore.ApiKeyCredentialProvider(this, 'AgentApiKey', {
      apiKeyCredentialProviderName: 'claimhound-agent-api-key',
      apiKey: SecretValue.secretsManager(SECRET_NAME, { jsonField: 'CLAIMHOUND_API_KEY' }),
    });
    const [beforeUrl, afterUrl] = fs
      .readFileSync(path.join(BUILD, 'agent-api.json'), 'utf8')
      .split('__SERVER_URL__');
    const target = gateway.addOpenApiTarget('AgentApi', {
      gatewayTargetName: TARGET,
      description: 'Read claims, quote payouts, record decisions and request sign-offs',
      apiSchema: agentcore.ApiSchema.fromInline(Fn.join('', [beforeUrl, apiUrl, afterUrl])),
      validateOpenApiSchema: false,
      credentialProviderConfigurations: [
        // Sent as "Authorization: Bearer <key>", which the backend accepts as the agent's key.
        agentcore.GatewayCredentialProvider.fromApiKeyIdentity(apiKey, {
          credentialLocation: agentcore.ApiKeyCredentialLocation.header(),
        }),
      ],
    });

    // Each tool named, on this Gateway only: AgentCore refuses a permit that would also cover tools
    // added later.
    const tools = AGENT_OPERATIONS.map(op => `AgentCore::Action::"${TARGET}___${op}"`).join(', ');
    const permit = policies.addPolicy('PermitAgent', {
      policyName: 'permit_agent',
      description: 'The agent may call its six tools on this Gateway',
      statement: agentcore.PolicyStatement.fromCedar(
        `permit(principal is AgentCore::IamEntity, action in [${tools}], ` +
          `resource == AgentCore::Gateway::"${gateway.gatewayArn}");`,
      ),
    });
    permit.node.addDependency(target);

    // The third check on the approval limit, beside the agent's own and the backend's: the Gateway
    // refuses a direct approval above the limit before it reaches the backend. It flattens a request
    // body into the tool's arguments, so the payout is context.input.payout_cents (optional: has).
    // Only approvals state a payout, so the rule needs no test of the decision (an enum, which the
    // Gateway types as an entity rather than a string).
    const limit = policies.addPolicy('ApprovalLimit', {
      policyName: 'approval_limit',
      description: 'Approvals above the limit must go through requestSignOff, never recordDecision',
      statement: agentcore.PolicyStatement.fromCedar(
        `forbid(principal is AgentCore::IamEntity, action == AgentCore::Action::"${TARGET}___recordDecision", ` +
          `resource == AgentCore::Gateway::"${gateway.gatewayArn}") ` +
          `when { context.input has payout_cents && context.input.payout_cents > ${APPROVAL_LIMIT_CENTS} };`,
      ),
    });
    limit.node.addDependency(target);

    // The agent service.
    const agent = new agentcore.Runtime(this, 'Agent', {
      runtimeName: 'claimhound_agent',
      description: 'ClaimHound claim agent, dispatcher, improver and Copilot',
      agentRuntimeArtifact: agentcore.AgentRuntimeArtifact.fromCodeAsset({
        path: path.join(BUILD, 'runtime'),
        runtime: agentcore.AgentCoreRuntime.PYTHON_3_12,
        entrypoint: ['main.py'],
      }),
      networkConfiguration: agentcore.RuntimeNetworkConfiguration.usingPublicNetwork(),
      lifecycleConfiguration: {
        idleRuntimeSessionTimeout: Duration.minutes(5),
        maxLifetime: Duration.hours(2),
      },
      environmentVariables: {
        CLAIMHOUND_SECRETS: SECRET_NAME,
        CLAIMHOUND_API_URL: apiUrl,
        CLAIMHOUND_GATEWAY_URL: gateway.gatewayUrl!,
        CLAIMHOUND_GATEWAY_TARGET: TARGET,
        CLAIMHOUND_CHECKPOINT_SETUP: 'false', // migrated once by `deploy.py seed`
      },
    });
    secret.grantRead(agent);
    gateway.grantInvoke(agent);

    // The backend finds the runtime through SSM: giving it the ARN directly would be circular, as
    // the runtime needs the backend's URL. Its grants sit in their own policy for the same reason.
    const runtimeParameter = new ssm.StringParameter(this, 'AgentRuntimeArn', {
      parameterName: RUNTIME_PARAMETER,
      description: "ClaimHound agent runtime's ARN, for the backend",
      stringValue: agent.agentRuntimeArn,
    });
    backend.addEnvironment('CLAIMHOUND_AGENT_RUNTIME_PARAMETER', RUNTIME_PARAMETER); // a literal: no dependency
    new iam.Policy(this, 'BackendCallsAgent', {
      roles: [backend.role!],
      statements: [
        new iam.PolicyStatement({
          actions: ['bedrock-agentcore:InvokeAgentRuntime'],
          resources: [agent.agentRuntimeArn, `${agent.agentRuntimeArn}/*`],
        }),
        new iam.PolicyStatement({
          actions: ['ssm:GetParameter'],
          resources: [runtimeParameter.parameterArn],
        }),
      ],
    });

    new CfnOutput(this, 'AppUrl', { value: site.url });
    new CfnOutput(this, 'RuntimeArn', { value: agent.agentRuntimeArn });
    new CfnOutput(this, 'RuntimeId', { value: agent.agentRuntimeId });
    new CfnOutput(this, 'GatewayUrl', { value: gateway.gatewayUrl! });
  }
}
