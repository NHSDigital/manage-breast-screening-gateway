from unittest.mock import MagicMock, patch

import pytest
from pydicom.dataset import Dataset
from pydicom.uid import generate_uid

from services.dicom import (
    DUPLICATE_SOP_INSTANCE,
    INVALID_ATTRIBUTE,
    MISSING_ATTRIBUTE,
    PROCESSING_FAILURE,
    SUCCESS,
)
from services.mwl.n_create import NCreate


class TestNCreate:
    @pytest.fixture
    def sop_instance_uid(self):
        return generate_uid()

    @pytest.fixture
    def storage(self):
        storage = MagicMock()
        storage.mpps_instance_exists.return_value = False
        storage.update_status.return_value = "source-msg-id"
        storage.get_source_attributes.return_value = ("source-msg-id", None)
        return storage

    @pytest.fixture(autouse=True)
    def notifier(self):
        """Never let a unit test report to a real API."""
        notifier = MagicMock()
        with patch("services.mwl.n_create.ProcedureStepNotifier", return_value=notifier):
            yield notifier

    @pytest.fixture
    def event(self, sop_instance_uid):
        event = MagicMock()

        # Mock request
        request = MagicMock()
        request.AffectedSOPInstanceUID = sop_instance_uid
        event.request = request

        # Mock attribute list (acts like a Dataset)
        attr_list = Dataset()
        attr_list.PerformedProcedureStepStatus = "IN PROGRESS"
        attr_list.Modality = "CT"

        # Scheduled Step Attributes
        sps = Dataset()
        sps.AccessionNumber = "ACC123"
        sps.StudyInstanceUID = generate_uid()

        attr_list.ScheduledStepAttributesSequence = [sps]

        event.attribute_list = attr_list
        return event

    def test_ncreate_success(self, storage, event, sop_instance_uid):
        """N-CREATE: N-CREATE success."""
        status, ds = NCreate(storage).call(event)

        assert status == SUCCESS
        assert ds is not None
        assert ds.SOPInstanceUID == sop_instance_uid
        assert ds.PerformedProcedureStepStatus == "IN PROGRESS"

        storage.mpps_instance_exists.assert_called_once_with(sop_instance_uid)
        storage.update_status.assert_called_once_with("ACC123", "IN PROGRESS", sop_instance_uid)

    def test_ncreate_missing_sop_instance_uid(self, storage, event):
        """N-CREATE missing SOP instance UID."""
        event.request.AffectedSOPInstanceUID = None

        status, ds = NCreate(storage).call(event)

        assert status == INVALID_ATTRIBUTE
        assert ds is None

    def test_ncreate_duplicate_sop_instance(self, storage, event):
        """N-CREATE duplicate SOP instance."""
        storage.mpps_instance_exists.return_value = True

        status, ds = NCreate(storage).call(event)

        assert status == DUPLICATE_SOP_INSTANCE
        assert ds is None

    def test_ncreate_missing_pps_status(self, storage, event):
        """N-CREATE missing pps status."""
        del event.attribute_list.PerformedProcedureStepStatus

        status, ds = NCreate(storage).call(event)

        assert status == MISSING_ATTRIBUTE
        assert ds is None

    def test_ncreate_invalid_pps_status(self, storage, event):
        """N-CREATE invalid pps status."""
        event.attribute_list.PerformedProcedureStepStatus = "COMPLETED"

        status, ds = NCreate(storage).call(event)

        assert status == INVALID_ATTRIBUTE
        assert ds is None

    def test_ncreate_missing_scheduled_step_sequence(self, storage, event):
        """N-CREATE missing scheduled step sequence."""
        del event.attribute_list.ScheduledStepAttributesSequence

        status, ds = NCreate(storage).call(event)

        assert status == MISSING_ATTRIBUTE
        assert ds is None

    def test_ncreate_processing_failure(self, storage, event):
        """N-CREATE processing failure."""
        storage.mpps_instance_exists.side_effect = Exception("Nooooo!")

        status, ds = NCreate(storage).call(event)

        assert status == PROCESSING_FAILURE
        assert ds is None

    def test_ncreate_acknowledges_an_unscheduled_procedure(self, storage, notifier, event):
        """No accession number means a patient registered on the modality; accept and ignore it."""
        del event.attribute_list.ScheduledStepAttributesSequence[0].AccessionNumber

        status, ds = NCreate(storage, notifier).call(event)

        assert status == SUCCESS
        assert ds is not None
        storage.update_status.assert_not_called()
        notifier.notify_in_background.assert_not_called()

    def test_ncreate_notifies_manage_that_imaging_started(self, storage, notifier, event, sop_instance_uid):
        """A started step is reported."""
        event.attribute_list.PerformedProcedureStepStartDate = "20261216"
        event.attribute_list.PerformedProcedureStepStartTime = "104200"

        status, _ = NCreate(storage, notifier).call(event)

        assert status == SUCCESS
        notifier.notify_in_background.assert_called_once_with(
            "source-msg-id", "IN PROGRESS", sop_instance_uid, "2026-12-16T10:42:00", base_url=None
        )

    def test_ncreate_reports_to_the_rubie_instance_that_created_the_item(
        self, storage, notifier, event, sop_instance_uid
    ):
        """The report goes to the item's source system, not just the configured default."""
        storage.get_source_attributes.return_value = ("source-msg-id", "https://rubie.example")

        status, _ = NCreate(storage).call(event)

        assert status == SUCCESS
        assert notifier.notify_in_background.call_args.kwargs["base_url"] == "https://rubie.example"

    def test_ncreate_does_not_notify_for_unknown_accession(self, storage, notifier, event):
        """Don't tell Rubie about an item it doesn't know about."""
        storage.update_status.return_value = None

        status, _ = NCreate(storage, notifier).call(event)

        assert status == SUCCESS
        notifier.notify_in_background.assert_not_called()
