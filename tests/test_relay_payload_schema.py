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


def create_item_with(section, field, value):
    """Build a create-item payload with one worklist_item field changed.

    ``section`` may be "item" for a direct field of worklist_item itself.
    """
    payload = worklist_item_action()
    target = payload["parameters"]["worklist_item"]
    if section != "item":
        target = target[section]
    target[field] = value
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

    @pytest.mark.parametrize(
        ("section", "field", "value"),
        [
            ("participant", "birth_date", "20240230"),
            ("participant", "birth_date", "00000000"),
            ("participant", "birth_date", "00000101"),
            ("participant", "birth_date", "18991231"),
            ("participant", "birth_date", "\u0662\u0660\u0662\u0664\u0660\u0661\u0660\u0661"),
            ("participant", "birth_date", "19900101\n"),
            ("scheduled", "date", "00000000"),
            ("scheduled", "date", "00000101"),
            ("scheduled", "date", "19991231"),
            ("scheduled", "date", "19000101"),
            ("scheduled", "date", "20261345"),
            ("scheduled", "time", "256199"),
            ("scheduled", "time", "999999"),
            ("procedure", "modality", "ZZZ"),
            ("procedure", "modality", "MG\n"),
        ],
    )
    def test_malformed_worklist_values_are_rejected(self, validator, section, field, value):
        """Impossible dates, out-of-range times and unknown modalities do not validate."""
        assert not validator.is_valid(create_item_with(section, field, value))

    @pytest.mark.parametrize(
        ("section", "field", "value"),
        [
            ("item", "accession_number", "   "),
            ("participant", "name", "   "),
            ("participant", "patient_id", "   "),
        ],
    )
    def test_whitespace_only_identifiers_are_rejected(self, validator, section, field, value):
        """Identifier fields must contain at least one non-whitespace character."""
        assert not validator.is_valid(create_item_with(section, field, value))

    def test_whitespace_only_action_id_is_rejected(self, validator):
        """The action id must contain at least one non-whitespace character."""
        assert not validator.is_valid(worklist_item_action(action_id="   "))

    @pytest.mark.parametrize(
        "url",
        [
            "https://run-breast-screening.nhs.uk\n",
            "https://run-breast-screening.nhs.uk:99999",
            "https://run-breast-screening.nhs.uk:\u0668\u0660\u0668\u0660",
            "https://-foo.run-breast-screening.nhs.uk",
            "https://not-run-breast-screening.nhs.uk",
        ],
    )
    def test_malformed_source_system_urls_are_rejected(self, validator, url):
        """Source URLs must be well-formed Rubie URLs or localhost URLs."""
        assert not validator.is_valid(worklist_item_action(source_system_url=url))

    @pytest.mark.parametrize(
        ("section", "field", "value"),
        [
            ("participant", "birth_date", "19000101"),
            ("participant", "birth_date", "20240229"),
            ("scheduled", "date", "20000101"),
            ("scheduled", "date", "20000229"),
            ("scheduled", "time", "235959"),
        ],
    )
    def test_valid_date_time_edge_values_are_accepted(self, validator, section, field, value):
        """Leap days and end-of-day times still validate after tightening the patterns."""
        assert validator.is_valid(create_item_with(section, field, value))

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
