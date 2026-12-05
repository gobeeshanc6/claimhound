"""Settings from AWS Secrets Manager, for the deployed Lambda and AgentCore Runtime.

Deployed, CLAIMHOUND_SECRETS names one secret: a JSON object of environment variable names to values
(DATABASE_URL, OPENROUTER_API_KEY, CLAIMHOUND_API_KEY, CLAIMHOUND_SECRET). They are loaded into the
environment before the settings are first read, so secrets never sit in a function's or runtime's
configuration, where anyone who can describe the resource could read them.

CLAIMHOUND_AGENT_RUNTIME_PARAMETER names an SSM parameter holding the agent runtime's ARN, for the
backend: the stack can't give the backend the ARN directly, because the runtime needs the backend's
URL first.
"""

from __future__ import annotations

import json
import os


def load_secrets() -> None:
    name = os.environ.get("CLAIMHOUND_SECRETS")
    if not name:
        return
    import boto3

    secret = boto3.client("secretsmanager").get_secret_value(SecretId=name)["SecretString"]
    for key, value in json.loads(secret).items():
        os.environ.setdefault(key, str(value))

    parameter = os.environ.get("CLAIMHOUND_AGENT_RUNTIME_PARAMETER")
    if parameter and not os.environ.get("CLAIMHOUND_AGENT_RUNTIME_ARN"):
        found = boto3.client("ssm").get_parameter(Name=parameter)["Parameter"]["Value"]
        os.environ["CLAIMHOUND_AGENT_RUNTIME_ARN"] = found
