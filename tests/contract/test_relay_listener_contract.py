"""
Consumer contract tests for worklist action messages consumed by RelayListener.

These tests verify that the gateway can consume worklist action payloads sent
by Manage Breast Screening via Azure Relay. The Pact message contract describes
the payload shapes the consumer expects.
"""

import json
from pathlib import Path

import pytest
from pact import Pact, match

from models import WorklistItem
from relay_listener import RelayListener
from services.storage import MWLStorage

PACT_DIR = Path(__file__).parent / "pacts"
PACT_FILE = PACT_DIR / "manage-breast-screening-gateway-manage-breast-screening.json"
CONSUMER = "manage-breast-screening-gateway"
PROVIDER = "manage-breast-screening"

pytestmark = pytest.mark.contract


@pytest.fixture(scope="module", autouse=True)
def clean_generated_pact():
    """Start fresh for this module only; pacts from other contract modules are left intact."""
    PACT_DIR.mkdir(parents=True, exist_ok=True)
    PACT_FILE.unlink(missing_ok=True)


@pytest.fixture(scope="module")
def pact():
    PACT_DIR.mkdir(parents=True, exist_ok=True)
    pact = Pact(CONSUMER, PROVIDER).with_specification("V4")
    yield pact
    pact.write_file(PACT_DIR)


def _create_item_payload():
    return {
        "action_id": match.regex("action-12345", regex=r"^.+$"),
        "action_type": "worklist.create_item",
        "source_system_url": match.regex(
            "https://example.run-breast-screening.nhs.uk",
            regex=(
                r"^(?:https://(?:[A-Za-z0-9-]+\.)*run-breast-screening\.nhs\.uk|https?://localhost)"
                r"(?::\d+)?(?:[/?#].*)?$"
            ),
        ),
        "parameters": {
            "worklist_item": {
                "participant": {
                    "nhs_number": match.regex("9990000018", regex=r"^\d{10}$"),
                    "name": match.regex("SMITH^JANE", regex=r"^.+$"),
                    "birth_date": match.regex("19900202", regex=r"^\d{8}$"),
                    "sex": match.regex("F", regex=r"^[A-Z]$"),
                },
                "scheduled": {
                    "date": match.regex("20240615", regex=r"^\d{8}$"),
                    "time": match.regex("101500", regex=r"^\d{6}$"),
                },
                "procedure": {
                    "modality": match.regex("MG", regex=r"^[A-Z]{2}$"),
                    "study_description": match.like("MAMMOGRAPHY"),
                },
                "accession_number": match.regex("ACC999999", regex=r"^.+$"),
            }
        },
    }


def _update_status_payload():
    return {
        "action_id": match.regex("action-12345", regex=r"^.+$"),
        "action_type": "worklist.update_status",
        "parameters": {
            "worklist_item": {
                "accession_number": match.regex("ACC999999", regex=r"^.+$"),
                "status": "IN PROGRESS",
            }
        },
    }


def _health_payload():
    return {
        "schema_version": match.integer(1),
        "action_id": match.regex("hc-123", regex=r"^.+$"),
        "action_type": "health",
    }


class TestRelayListenerWorklistContract:
    def test_consume_worklist_action_messages(self, pact: Pact, tmp_dir):
        """Contract: relay listener consumes worklist create, update status, and health actions."""
        storage = MWLStorage(db_path=f"{tmp_dir}/contract_worklist.db")
        listener = RelayListener(storage)

        (
            pact
            .upon_receiving("a worklist.create_item action", interaction="Async")
            .given("no worklist item exists for the accession number")
            .with_body(_create_item_payload())
        )
        (
            pact
            .upon_receiving("a worklist.update_status action", interaction="Async")
            .given("a worklist item exists for the accession number")
            .with_body(_update_status_payload())
        )
        (
            pact
            .upon_receiving("a health check action", interaction="Async")
            .given("the gateway is running")
            .with_body(_health_payload())
        )

        def handler(body: str | bytes | None, metadata: dict):
            payload = json.loads(str(body))
            action_type = payload["action_type"]

            if action_type == "worklist.create_item":
                response = listener.process_action(payload)

                assert response["status"] == "created"
                assert response["action_id"] == payload["action_id"]

                stored = storage.find_worklist_items()
                assert len(stored) == 1
                item = stored[0]
                assert item.accession_number == payload["parameters"]["worklist_item"]["accession_number"]
                assert item.source_message_id == payload["action_id"]
                assert item.source_system_url == payload["source_system_url"]

            elif action_type == "worklist.update_status":
                # Ensure the referenced item exists before applying the status update.
                accession_number = payload["parameters"]["worklist_item"]["accession_number"]
                if not storage.find_worklist_items(accession_number=accession_number):
                    storage.store_worklist_item(
                        WorklistItem(
                            accession_number=accession_number,
                            modality="MG",
                            patient_birth_date="19900202",
                            patient_id="999123456",
                            patient_name="SMITH^JANE",
                            scheduled_date="20240615",
                            scheduled_time="101500",
                            source_message_id="seed-action",
                            study_description="MAMMOGRAPHY",
                        )
                    )

                response = listener.process_action(payload)

                assert response == {
                    "accession_number": accession_number,
                    "status": "updated",
                }
            elif action_type == "health":
                response = listener.process_action(payload)

                assert response["status"] == "ok"
                assert response["action_id"] == payload["action_id"]
                assert {"healthy", "version", "listener_uptime_seconds", "checks"} <= set(response["health"])
                assert {"mwl_port", "pacs_port", "disk"} <= set(response["health"]["checks"])
            else:
                raise AssertionError(f"Unexpected action_type: {action_type}")

        pact.verify(handler, "Async")
