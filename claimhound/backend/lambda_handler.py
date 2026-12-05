"""The backend and dashboard on AWS Lambda, behind a Function URL."""

from claimhound.secrets import load_secrets

load_secrets()  # before anything reads the settings

from mangum import Mangum  # noqa: E402

from claimhound.backend.app import create_app  # noqa: E402

handler = Mangum(create_app(), lifespan="off")
