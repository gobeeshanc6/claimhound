"""Deploy ClaimHound to AWS, try it, and take it down again.

    uv run python deploy/aws/deploy.py all         # secret, build, deploy, seed, smoke
    uv run python deploy/aws/deploy.py teardown    # everything the deploy made, and the secret

Steps, each runnable on its own: secret | build | deploy | seed | smoke | teardown

The stack (deploy/aws/cdk) puts the backend and dashboard on Lambda behind a Function URL, the agent
service on Amazon Bedrock AgentCore Runtime, and the claim agent's operations behind an AgentCore
Gateway with Cedar policies. Settings come from .env: AWS_DATABASE_URL (Postgres, e.g. Supabase's
session pooler), OPENROUTER_API_KEY, CLAIMHOUND_API_KEY and CLAIMHOUND_SECRET. They go into one Secrets
Manager secret that the functions read at start-up. This script never prints a secret's value.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import boto3
import httpx
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))  # for claimhound itself, when run as a script
CDK = ROOT / "deploy" / "aws" / "cdk"
BUILD = ROOT / "build"
OUTPUTS = ROOT / "deploy" / "aws" / "outputs.json"
ENV_FILE = ROOT / ".env"
REGION = os.environ.get("AWS_REGION", "us-east-1")
SECRET_NAME = "claimhound/app"
STACK = "ClaimHound"

# Secret entries and the .env keys they come from.
SECRET_FROM_ENV = {
    "DATABASE_URL": "AWS_DATABASE_URL",
    "OPENROUTER_API_KEY": "OPENROUTER_API_KEY",
    "CLAIMHOUND_API_KEY": "CLAIMHOUND_API_KEY",
    "CLAIMHOUND_SECRET": "CLAIMHOUND_SECRET",
    "CLAIMHOUND_HANDLER_PASSWORD": "AWS_HANDLER_PASSWORD",
}
# Settings copied across when .env sets them.
OPTIONAL_SETTINGS = [
    "CLAIMHOUND_AGENT_MODEL",
    "CLAIMHOUND_SCREEN_MODEL",
    "CLAIMHOUND_COPILOT_MODEL",
    "CLAIMHOUND_IMPROVER_MODEL",
    "CLAIMHOUND_JUDGE_MODEL",
    "CLAIMHOUND_IMPROVER_BUDGET",
]
SMOKE_HANDLER = "priya.rahman@kibblemutual.example"

RUNTIME_MAIN = '''"""AgentCore Runtime entrypoint: ClaimHound's agent service (see claimhound/agent/runtime.py)."""

from claimhound.agent.runtime import app

if __name__ == "__main__":
    app.run()
'''


def env() -> dict[str, str]:
    return {key: value for key, value in dotenv_values(ENV_FILE).items() if value is not None}


def handler_password() -> str:
    """The deployed handlers' password: made once, kept in .env, never the local default."""
    current = env().get("AWS_HANDLER_PASSWORD")
    if current:
        return current
    password = secrets.token_urlsafe(18)
    with ENV_FILE.open("a") as file:
        file.write(
            f"\n# Sign-in password for the deployed dashboard's handlers\nAWS_HANDLER_PASSWORD={password}\n"
        )
    print(
        "Made a handler password for the deployment and saved it in .env as AWS_HANDLER_PASSWORD."
    )
    return password


def step_secret() -> None:
    handler_password()
    values = env()
    missing = [source for source in SECRET_FROM_ENV.values() if not values.get(source)]
    if missing:
        sys.exit(f"Set these in .env first: {', '.join(missing)}")
    payload = {name: values[source] for name, source in SECRET_FROM_ENV.items()}
    payload |= {key: values[key] for key in OPTIONAL_SETTINGS if values.get(key)}
    client = boto3.client("secretsmanager", region_name=REGION)
    try:
        client.describe_secret(SecretId=SECRET_NAME)
        client.put_secret_value(SecretId=SECRET_NAME, SecretString=json.dumps(payload))
        print(f"Updated secret {SECRET_NAME} ({len(payload)} entries).")
    except client.exceptions.ResourceNotFoundException:
        client.create_secret(
            Name=SECRET_NAME,
            Description="ClaimHound settings: database URL, model and app keys",
            SecretString=json.dumps(payload),
            Tags=[{"Key": "project", "Value": "claimhound"}],
        )
        print(f"Created secret {SECRET_NAME} ({len(payload)} entries).")


def step_build() -> None:
    """Two bundles for arm64 Linux, sharing one locked set of dependencies, and the agent API."""
    run(["npm", "run", "build"], cwd=ROOT / "dashboard")
    BUILD.mkdir(exist_ok=True)
    requirements = BUILD / "requirements.txt"
    run(
        [
            "uv",
            "export",
            "--frozen",
            "--no-dev",
            "--no-hashes",
            "--no-emit-project",
            "--format",
            "requirements-txt",
            "-q",
            "-o",
            str(requirements),
        ]
    )
    deps, stamp = BUILD / "deps", BUILD / "deps.requirements.txt"
    if not stamp.exists() or stamp.read_text() != requirements.read_text():
        shutil.rmtree(deps, ignore_errors=True)
        run(
            [
                "uv",
                "pip",
                "install",
                "-q",
                "-r",
                str(requirements),
                "--target",
                str(deps),
                "--python-version",
                "3.12",
                "--python-platform",
                "aarch64-manylinux_2_28",
                "--only-binary",
                ":all:",
            ]
        )
        shutil.copy(requirements, stamp)

    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store")
    for bundle in ("backend", "runtime"):
        target = BUILD / bundle
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(deps, target, ignore=ignore, symlinks=True)
        for part in ("claimhound", "context", "data"):
            shutil.copytree(ROOT / part, target / part, ignore=ignore)
    shutil.copytree(ROOT / "dashboard" / "dist", BUILD / "backend" / "dashboard" / "dist")
    (BUILD / "runtime" / "main.py").write_text(RUNTIME_MAIN)

    from claimhound.backend.app import create_app
    from claimhound.backend.db import make_engine
    from claimhound.backend.openapi import agent_openapi

    spec = agent_openapi(create_app(make_engine("sqlite://"), link_agent=False), "__SERVER_URL__")
    (BUILD / "agent-api.json").write_text(json.dumps(spec))
    for bundle in ("backend", "runtime"):
        print(f"{bundle}: {size(BUILD / bundle) / 1e6:.0f} MB unzipped")
    print(f"agent API: {sum(len(ops) for ops in spec['paths'].values())} operations")


def step_deploy() -> None:
    account = boto3.client("sts", region_name=REGION).get_caller_identity()["Account"]
    cdk_env = {**os.environ, "CDK_DEFAULT_ACCOUNT": account, "CDK_DEFAULT_REGION": REGION}
    if not (CDK / "node_modules").exists():
        run(["npm", "install", "--no-audit", "--no-fund"], cwd=CDK)
    if not bootstrapped():
        run(["npx", "cdk", "bootstrap", f"aws://{account}/{REGION}"], cwd=CDK, env=cdk_env)
    run(
        [
            "npx",
            "cdk",
            "deploy",
            STACK,
            "--require-approval",
            "never",
            "--outputs-file",
            str(OUTPUTS),
        ],
        cwd=CDK,
        env=cdk_env,
    )
    out = outputs()
    logs = boto3.client("logs", region_name=REGION)
    prefix = f"/aws/bedrock-agentcore/runtimes/{out['RuntimeId']}"
    for group in logs.describe_log_groups(logGroupNamePrefix=prefix)["logGroups"]:
        logs.put_retention_policy(logGroupName=group["logGroupName"], retentionInDays=7)
    print(f"\nClaimHound is up: {out['AppUrl']}")


def step_seed() -> None:
    """Load the book of business into the deployed database (dropping ClaimHound's tables first),
    and create the agent's checkpoint tables, which the runtime doesn't do itself."""
    database = {**os.environ, "DATABASE_URL": env()["AWS_DATABASE_URL"]}
    run([sys.executable, "-m", "claimhound.agent.checkpoints"], env=database)
    run(
        [sys.executable, "-m", "claimhound.backend.seed"],
        env={**database, "CLAIMHOUND_HANDLER_PASSWORD": handler_password()},
    )


def step_smoke() -> None:
    url = outputs()["AppUrl"].rstrip("/")
    with httpx.Client(base_url=url, timeout=60.0) as http:
        check("health", http.get("/api/health").json() == {"status": "ok"})
        check("dashboard", '<div id="root">' in http.get("/").text)
        token = http.post(
            "/api/auth/sign-in", json={"email": SMOKE_HANDLER, "password": handler_password()}
        ).json()["token"]
        queue = http.get(
            "/api/claims",
            headers={"Authorization": f"Bearer {token}"},
            params={"set": "queue", "status": "received"},
        ).json()
        check(f"queue ({len(queue)} claims waiting)", len(queue) > 0)
        check(
            "agent routes need the key", http.get("/api/customers/C-1/memories").status_code == 401
        )


def step_teardown() -> None:
    account = boto3.client("sts", region_name=REGION).get_caller_identity()["Account"]
    cdk_env = {**os.environ, "CDK_DEFAULT_ACCOUNT": account, "CDK_DEFAULT_REGION": REGION}
    if (BUILD / "agent-api.json").exists():
        run(["npx", "cdk", "destroy", STACK, "--force"], cwd=CDK, env=cdk_env)
    else:
        boto3.client("cloudformation", region_name=REGION).delete_stack(StackName=STACK)
        print(f"Deleting stack {STACK} (no build here to synthesise it from).")
    logs = boto3.client("logs", region_name=REGION)
    prefix = "/aws/bedrock-agentcore/runtimes/claimhound_agent-"  # every deploy's runtime
    for group in logs.describe_log_groups(logGroupNamePrefix=prefix)["logGroups"]:
        logs.delete_log_group(logGroupName=group["logGroupName"])
        print(f"Deleted log group {group['logGroupName']}")
    client = boto3.client("secretsmanager", region_name=REGION)
    try:
        # Everything in it is a copy of .env, so nothing is lost by skipping the recovery window,
        # and a later deploy can create the secret again straight away.
        client.delete_secret(SecretId=SECRET_NAME, ForceDeleteWithoutRecovery=True)
        print(f"Deleted secret {SECRET_NAME}")
    except client.exceptions.ResourceNotFoundException:
        pass
    OUTPUTS.unlink(missing_ok=True)
    print("Torn down. The CDK bootstrap stack (CDKToolkit) and the database are left as they are.")


def bootstrapped() -> bool:
    ssm = boto3.client("ssm", region_name=REGION)
    try:
        ssm.get_parameter(Name="/cdk-bootstrap/hnb659fds/version")
        return True
    except ssm.exceptions.ParameterNotFound:
        return False


def outputs() -> dict[str, Any]:
    return json.loads(OUTPUTS.read_text())[STACK]


def size(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file() and not f.is_symlink())


def check(what: str, ok: bool) -> None:
    print(f"{'ok  ' if ok else 'FAIL'} {what}")
    if not ok:
        sys.exit(1)


def run(command: list[str], cwd: Path = ROOT, env: dict[str, str] | None = None) -> None:
    subprocess.run(command, cwd=cwd, env=env, check=True)


STEPS = {
    "secret": step_secret,
    "build": step_build,
    "deploy": step_deploy,
    "seed": step_seed,
    "smoke": step_smoke,
    "teardown": step_teardown,
}

if __name__ == "__main__":
    names = sys.argv[1:] or ["all"]
    if names == ["all"]:
        names = ["secret", "build", "deploy", "seed", "smoke"]
    unknown = [name for name in names if name not in STEPS]
    if unknown:
        sys.exit(f"Unknown step {unknown[0]}; choose from {', '.join(STEPS)} or all")
    for name in names:
        print(f"\n== {name}")
        STEPS[name]()
