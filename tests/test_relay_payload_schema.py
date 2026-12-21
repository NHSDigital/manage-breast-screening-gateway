import json
from copy import deepcopy
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

ROOT_DIR = Path(__file__).parent.parent
SCHEMA_PATH = ROOT_DIR / "docs" / "relay-listener" / "relay-payload.schema.json"


WORKLIST_ITEM = {
    "accession_number": "ACC999999",
    "participant": {
        "nhs_number": "999123456",
        "patient_id": "999123456",
        "name": "SMITH^JANE",
        "birth_date": "19900202",
        "sex": "F",
    },
    "scheduled": {"date": "20240615", "time": "101500"},
    "procedure": {"modality": "MG", "study_description": "Rubie Breast Screening"},
}


def worklist_item_action(**overrides):
    """Build a worklist.create_item payload with optional top-level overrides."""
    payload = {
        "schema_version": 1,
        "action_id": "action-12345",
        "action_type": "worklist.create_item",
        "timestamp": "2026-06-15T10:15:00+00:00",
        "source_system": "manage-breast-screening",
        "source_system_url": "https://example.run-breast-screening.nhs.uk",
        "source_reference": {"appointment_id": "apt-1", "participant_id": "999123456"},
        "parameters": {"worklist_item": deepcopy(WORKLIST_ITEM)},
    }
    payload.update(overrides)
    return payload


def update_status_action(status):
    """Build a worklist.update_status payload for a given status value."""
    return {
        "schema_version": 1,
        "action_id": "action-12345",
        "action_type": "worklist.update_status",
        "parameters": {"worklist_item": {"accession_number": "ACC999999", "status": status}},
    }


SUPPORTED_PAYLOADS = {
    "health": {
        "schema_version": 1,
        "action_id": "hc-123",
        "action_type": "health",
    },
    "echo": {
        "action_type": "echo",
        "message": "Hello, Relay!",
    },
    "worklist.create_item": worklist_item_action(),
    "worklist.create_test_item": worklist_item_action(
        action_type="worklist.create_test_item",
        source_reference={"appointment_id": "null", "participant_id": "TEST"},
        parameters={
            "worklist_item": deepcopy(WORKLIST_ITEM),
            "emulate_modality": False,
        },
    ),
    "worklist.update_status": update_status_action("IN PROGRESS"),
}


@pytest.fixture
def schema():
    return json.loads(SCHEMA_PATH.read_text())


@pytest.fixture
def validator(schema):
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)


class TestRelayPayloadSchema:
    def test_schema_is_valid(self, schema):
        """The relay payload schema itself is a valid JSON Schema."""
        Draft202012Validator.check_schema(schema)

    @pytest.mark.parametrize(("action_type", "payload"), SUPPORTED_PAYLOADS.items())
    def test_supported_payload_validates_against_schema(self, validator, action_type, payload):
        """Each supported relay action payload validates against the schema."""
        errors = sorted(validator.iter_errors(payload), key=lambda error: list(error.path))
        assert errors == []

    def test_listener_payload_fixture_validates_against_schema(self, validator, listener_payload):
        """The listener_payload test example validates against the schema."""
        errors = sorted(validator.iter_errors(listener_payload), key=lambda error: list(error.path))
        assert errors == []

    def test_unknown_action_type_is_rejected(self, validator):
        """A payload with an unsupported action_type does not validate."""
        payload = worklist_item_action(action_type="worklist.unknown_action")
        assert not validator.is_valid(payload)

    def test_missing_worklist_item_fields_are_rejected(self, validator):
        """A create-item payload missing required worklist fields does not validate."""
        payload = worklist_item_action()
        del payload["parameters"]["worklist_item"]["accession_number"]
        assert not validator.is_valid(payload)

    @pytest.mark.parametrize(
        "status",
        [
            "IN PROGRESS",
            "COMPLETED",
            "DISCONTINUED",
            "in progress",
            "Completed",
            "discontinued",
            "In Progress",
        ],
    )
    def test_valid_update_statuses_are_accepted(self, validator, status):
        """The supported statuses validate in any case, matching the gateway's .upper() normalisation."""
        assert validator.is_valid(update_status_action(status))

    @pytest.mark.parametrize(
        "status",
        ["", "SCHEDULED", "IN PROGRESS ", "IN PROGRES", "COMPLETED\n"],
    )
    def test_invalid_update_statuses_are_rejected(self, validator, status):
        """Only complete status strings validate, with no trailing characters."""
        assert not validator.is_valid(update_status_action(status))

    def test_malformed_timestamp_is_rejected(self, validator):
        """A timestamp that is not a valid RFC 3339 date-time fails format validation."""
        payload = worklist_item_action(timestamp="not-a-date")
        errors = list(validator.iter_errors(payload))
        assert errors
        # The action branches are combined with oneOf, so the format failure
        # is reported as a child error of the oneOf error.
        assert any(error.validator == "format" for top_error in errors for error in top_error.context)
