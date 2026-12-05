#!/usr/bin/env node
import { App } from 'aws-cdk-lib';
import { ClaimHoundStack } from '../lib/claimhound-stack';

const app = new App();
new ClaimHoundStack(app, 'ClaimHound', {
  env: { account: process.env.CDK_DEFAULT_ACCOUNT, region: process.env.CDK_DEFAULT_REGION ?? 'us-east-1' },
  description: 'ClaimHound: agentic pet-insurance claims on Lambda and Amazon Bedrock AgentCore',
  tags: { project: 'claimhound' },
});
