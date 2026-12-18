import pytest


@pytest.fixture
def local_dev_auth(monkeypatch):
    """Local-dev auth config: static CLOUD_API_TOKEN, no managed identity.
    Yields the configured token for assertions.
    """
    monkeypatch.delenv("CLOUD_API_RESOURCE", raising=False)
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.setenv("CLOUD_API_TOKEN", "contract-test-token")
    return "contract-test-token"
