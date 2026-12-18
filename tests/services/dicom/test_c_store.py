from io import BytesIO
from unittest.mock import Mock, PropertyMock, patch

import pydicom
import pytest
from pydicom.uid import JPEG2000

from services.dicom import FAILURE, MISSING_ATTRIBUTE, REFUSED_NOT_AUTHORISED, SUCCESS
from services.dicom.c_store import CStore
from services.dicom.image_compressor import ImageCompressor
from services.dicom.validation_failure_notifier import ValidationFailureNotifier
from services.dicom.validator import DicomValidationError, DicomValidator


class TestCStore:
    @pytest.fixture
    def mock_event(self, dataset_with_pixels):
        """Create a mock DICOM event using the shared dataset fixture."""
        # Customize the shared dataset for these tests
        dataset_with_pixels.AccessionNumber = "ABC123"
        dataset_with_pixels.SOPInstanceUID = "1.2.3.4.5.6"  # gitleaks:allow
        dataset_with_pixels.PatientID = "9990001112"
        dataset_with_pixels.PatientName = "JANE^SMITH"
        dataset_with_pixels.StudyInstanceUID = "1.2.3.4.5.6.7"  # gitleaks:allow
        dataset_with_pixels.SOPClassUID = "1.2.840.10008.5.1.4.1.1.1.2"  # gitleaks:allow

        # Wrap in PropertyMock to simulate DICOM event
        event = PropertyMock()
        event.file_meta = dataset_with_pixels.file_meta
        event.dataset = dataset_with_pixels
        event.assoc.requestor.ae_title = "ae-title"
        return event

    @pytest.fixture
    @patch(f"{CStore.__module__}.PACSStorage")
    def mock_storage(self, mock_pacs_storage):
        return mock_pacs_storage.return_value

    @pytest.fixture
    @patch(f"{CStore.__module__}.MWLStorage")
    def mock_mwl(self, mock_mwl):
        mwl_storage = mock_mwl.return_value
        mwl_storage.get_source_message_id.return_value = "action-uuid-123"
        mwl_storage.get_source_attributes.return_value = ("action-uuid-123", "https://example.com")
        return mwl_storage

    def test_no_worklist_item_fails(self, mock_storage, mock_mwl, mock_event):
        """No worklist item fails."""
        mock_mwl.get_source_attributes.return_value = (None, None)
        subject = CStore(mock_storage, mock_mwl)

        assert subject.call(mock_event) == REFUSED_NOT_AUTHORISED

    def test_no_sop_instance_uid_fails(self, mock_storage, mock_mwl, mock_event):
        """No SOP instance UID fails."""
        subject = CStore(mock_storage, mock_mwl)
        mock_event.dataset.SOPInstanceUID = None

        assert subject.call(mock_event) == MISSING_ATTRIBUTE

    def test_no_accession_number_fails(self, mock_storage, mock_mwl, mock_event):
        """No accession number fails."""
        subject = CStore(mock_storage, mock_mwl)
        mock_event.dataset.AccessionNumber = None

        assert subject.call(mock_event) == MISSING_ATTRIBUTE

    def test_no_patient_id_fails(self, mock_storage, mock_mwl, mock_event):
        """No patient id fails."""
        subject = CStore(mock_storage, mock_mwl)
        mock_event.dataset.PatientID = None

        assert subject.call(mock_event) == MISSING_ATTRIBUTE

    def test_existing_sop_instance_uid(self, mock_storage, mock_mwl, mock_event):
        """Existing SOP instance UID."""
        mock_storage.store_instance.side_effect = pydicom.uid.generate_uid()
        subject = CStore(mock_storage, mock_mwl)

        assert subject.call(mock_event) == SUCCESS
        mock_storage.store_instance.assert_called_once()

    def test_valid_event_is_stored(self, mock_storage, mock_mwl, mock_event):
        """Valid event is stored."""
        mock_storage.instance_exists.return_value = False
        subject = CStore(mock_storage, mock_mwl)

        assert subject.call(mock_event) == SUCCESS

        # Verify store_instance was called with correct metadata
        # Note: bytes will be compressed, so we can't compare exact bytes
        call_args = mock_storage.store_instance.call_args
        assert call_args[0][0] == "1.2.3.4.5.6"  # gitleaks:allow
        assert call_args[0][2] == {  # Metadata
            "accession_number": "ABC123",
            "patient_id": "9990001112",
            "patient_name": "JANE^SMITH",
            "source_message_id": "action-uuid-123",
            "source_system_url": "https://example.com",
        }
        assert call_args[0][3] == "ae-title"  # AE Title

    def test_storage_error_fails(self, mock_storage, mock_mwl, mock_event):
        """Storage error fails."""
        mock_storage.store_instance.side_effect = Exception("Nooooo!")
        subject = CStore(mock_storage, mock_mwl)

        assert subject.call(mock_event) == FAILURE

    def test_failure_hexcode(self):
        """C-STORE: Failure hexcode."""
        assert FAILURE == 0xC000

    def test_success_hexcode(self):
        """C-STORE: Success hexcode."""
        assert SUCCESS == 0x0000

    def test_compressor_is_called(self, mock_storage, mock_mwl, mock_event):
        """Compressor is called."""
        mock_storage.instance_exists.return_value = False
        mock_compressor = Mock(spec=ImageCompressor)
        mock_compressor.compress.return_value = mock_event.dataset

        subject = CStore(mock_storage, mock_mwl, compressor=mock_compressor)
        assert subject.call(mock_event) == SUCCESS

        mock_compressor.compress.assert_called_once()

    def test_compression_applied_on_storage(self, mock_storage, mock_mwl, mock_event):
        """Verify images are compressed before storage (integration test with real compressor)."""
        mock_storage.instance_exists.return_value = False
        # Use real ImageCompressor to verify end-to-end compression
        subject = CStore(mock_storage, mock_mwl, compressor=ImageCompressor())

        assert subject.call(mock_event) == SUCCESS

        # Verify stored bytes are JPEG 2000 compressed
        stored_bytes = mock_storage.store_instance.call_args[0][1]
        stored_ds = pydicom.dcmread(BytesIO(stored_bytes), force=True)
        assert stored_ds.file_meta.TransferSyntaxUID == JPEG2000

    def test_validation_failure_notifies_manage(self, mock_storage, mock_mwl, mock_event):
        """When validation fails and accession is in MWL, notify manage."""
        mock_validator = Mock(spec=DicomValidator)
        mock_validator.validate_dataset.side_effect = DicomValidationError("Missing required tag")

        mock_mwl.get_source_message_id.return_value = "action-uuid-123"

        mock_notifier = Mock(spec=ValidationFailureNotifier)

        subject = CStore(mock_storage, mock_mwl, validator=mock_validator, notifier=mock_notifier)
        assert subject.call(mock_event) == FAILURE

        mock_notifier.notify.assert_called_once_with("action-uuid-123", "DICOM validation failed: Missing required tag")

    def test_worklist_marked_in_progress_on_success(self, mock_storage, mock_mwl, mock_event):
        """Worklist marked in progress on success."""
        subject = CStore(mock_storage, mock_mwl)

        assert subject.call(mock_event) == SUCCESS

        mock_mwl.update_status.assert_called_once_with("ABC123", "IN PROGRESS")

    def test_worklist_not_updated_on_store_failure(self, mock_storage, mock_mwl, mock_event):
        """Worklist not updated on store failure."""
        mock_storage.store_instance.side_effect = Exception("store failed")
        subject = CStore(mock_storage, mock_mwl)

        assert subject.call(mock_event) == FAILURE

        mock_mwl.update_status.assert_not_called()

    def test_worklist_update_error_does_not_fail_store(self, mock_storage, mock_mwl, mock_event):
        """Worklist update error does not fail store."""
        mock_mwl.update_status.side_effect = Exception("db error")
        subject = CStore(mock_storage, mock_mwl)

        assert subject.call(mock_event) == SUCCESS

    def test_validation_failure_accession_not_in_mwl(self, mock_storage, mock_mwl, mock_event):
        """When accession is not in MWL, validation failure returns FAILURE without calling notify."""
        mock_validator = Mock(spec=DicomValidator)
        mock_validator.validate_dataset.side_effect = DicomValidationError("Missing required tag")

        mock_mwl.get_source_attributes.return_value = (None, None)

        mock_notifier = Mock(spec=ValidationFailureNotifier)

        subject = CStore(mock_storage, validator=mock_validator, mwl_storage=mock_mwl, notifier=mock_notifier)
        assert subject.call(mock_event) == REFUSED_NOT_AUTHORISED

        mock_notifier.notify.assert_not_called()
