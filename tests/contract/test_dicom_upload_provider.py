"""
Provider verification for the Rubie DICOM upload API.

This replays the generated consumer pact against the live API documented at
http://localhost:8000/api/v1/docs. The provider state handler seeds the test
action needed by the upload interaction.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import requests
from dotenv import dotenv_values
from pact import Verifier

from .test_dicom_upload_contract import (
    SUCCESS_ACTION_ID,
    SUCCESS_DESCRIPTION,
)

pytestmark = pytest.mark.contract

ROOT_DIR = Path(__file__).resolve().parents[2]
PACT_DIR = Path(__file__).parent / "pacts"
PACT_FILE = PACT_DIR / "manage-breast-screening-gateway-manage-breast-screening-api.json"
CONSUMER_TEST = Path(__file__).parent / "test_dicom_upload_contract.py"
SUCCESS_STATE = "a gateway action exists for the source message id"


@pytest.fixture(autouse=True)
def pact_do_not_track(monkeypatch):
    monkeypatch.setenv("PACT_DO_NOT_TRACK", "true")


@pytest.fixture(scope="module")
def provider_config():
    env_file = dotenv_values(ROOT_DIR / ".env")
    url = os.getenv("RUBIE_API_URL", "http://localhost:8000").rstrip("/")
    token = (
        os.getenv("RUBIE_API_TOKEN") or os.getenv("CLOUD_API_TOKEN") or env_file.get("CLOUD_API_TOKEN") or "testtoken"
    )

    try:
        response = requests.get(
            f"{url}/api/v1/status",
            headers={"Authorization": f"Bearer {token}"},
            timeout=2,
        )
    except requests.RequestException as exc:
        pytest.skip(f"Rubie API is not available at {url}: {exc}")

    if response.status_code != 200:
        pytest.fail(f"Rubie API at {url} returned {response.status_code} for /status")

    return url, token


@pytest.fixture(scope="module")
def pact_file():
    """Regenerate only the DICOM API pact, leaving other modules' pacts intact."""
    PACT_FILE.unlink(missing_ok=True)
    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(CONSUMER_TEST), "-q", "--no-cov"],
        cwd=ROOT_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        pytest.fail(f"Could not generate pact file:\n{result.stdout}\n{result.stderr}")

    if not PACT_FILE.is_file():
        pytest.fail(f"Pact file was not generated at {PACT_FILE}")

    return PACT_FILE


def _rubie_project_dir() -> Path | None:
    configured = os.getenv("RUBIE_PROJECT_DIR")
    candidates = [Path(configured).resolve()] if configured else [ROOT_DIR.parent / "dtos-manage-breast-screening"]
    return next((path for path in candidates if (path / "manage.py").is_file()), None)


def _rubie_python(project_dir: Path) -> Path:
    for candidate in (project_dir / ".venv/bin/python", project_dir / ".venv/Scripts/python.exe"):
        if candidate.is_file():
            return candidate
    return Path(sys.executable)


def _set_gateway_action_exists(**_kwargs) -> None:
    """Seed the test action the upload interaction expects, if the local app is available."""
    project_dir = _rubie_project_dir()
    if project_dir is None:
        return

    code = (
        "from manage_breast_screening.gateway.models import GatewayTestAction\n"
        f"GatewayTestAction.objects.get_or_create(id='{SUCCESS_ACTION_ID}')\n"
    )
    result = subprocess.run(
        [str(_rubie_python(project_dir)), str(project_dir / "manage.py"), "shell", "-c", code],
        cwd=project_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise AssertionError(f"Could not seed provider state: {result.stderr}")


def test_verify_dicom_upload_success_contract(provider_config, pact_file):
    """Verify the DICOM upload success contract against the Rubie API."""
    url, token = provider_config

    verifier = Verifier("manage-breast-screening-api")
    verifier.add_source(pact_file)
    verifier.add_transport(url=url)
    verifier.add_custom_header("Authorization", f"Bearer {token}")
    verifier.state_handler({
        "": lambda **_kwargs: None,
        SUCCESS_STATE: _set_gateway_action_exists,
    })
    # The local API has authorisation bypassed, so the 403 interaction cannot be
    # replayed against it. It remains a consumer-side contract only.
    verifier.filter(
        description=f"^{re.escape(SUCCESS_DESCRIPTION)}$",
        state=f"^{re.escape(SUCCESS_STATE)}$",
    )
    verifier.verify()
