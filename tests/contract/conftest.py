from pathlib import Path

import pytest

PACT_DIR = Path(__file__).parent / "pacts"


@pytest.fixture(scope="session", autouse=True)
def clean_generated_pacts():
    """Pact files accumulate interactions when written to, so start fresh each run."""
    PACT_DIR.mkdir(parents=True, exist_ok=True)
    for pact_file in PACT_DIR.glob("*.json"):
        pact_file.unlink()


@pytest.fixture
def local_dev_auth(monkeypatch):
    """Local-dev auth config: static CLOUD_API_TOKEN, no managed identity.
    Yields the configured token for assertions.
    """
    monkeypatch.delenv("CLOUD_API_RESOURCE", raising=False)
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.setenv("CLOUD_API_TOKEN", "contract-test-token")
    return "contract-test-token"
