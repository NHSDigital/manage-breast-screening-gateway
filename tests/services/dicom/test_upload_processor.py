from pathlib import Path
from unittest.mock import Mock, mock_open, patch

import pytest
from pydicom.uid import generate_uid

from models import WorklistItem
from services.dicom.upload_processor import UploadProcessor
from services.storage import MWLStorage, PACSStorage


@pytest.fixture
def mock_pacs_storage():
    """Create mock PACS storage."""
    storage = Mock()
    storage.storage_root = Path("/tmp/storage")
    return storage


@pytest.fixture
def mock_mwl_storage():
    """Create mock MWL storage."""
    return Mock()


@pytest.fixture
def mock_uploader():
    """Create mock DICOM uploader."""
    return Mock()


@pytest.fixture
def processor(mock_pacs_storage, mock_mwl_storage, mock_uploader):
    """Create UploadProcessor with mocked dependencies."""
    return UploadProcessor(
        pacs_storage=mock_pacs_storage,
        mwl_storage=mock_mwl_storage,
        uploader=mock_uploader,
        max_retries=3,
    )


class TestUploadProcessor:
    def test_process_batch_with_no_pending(self, processor, mock_pacs_storage):
        """Process batch with no pending."""
        mock_pacs_storage.get_pending_uploads.return_value = []

        result = processor.process_batch(limit=10)

        assert result == 0
        mock_pacs_storage.get_pending_uploads.assert_called_once_with(limit=10, max_retries=3)

    def test_process_batch_processes_all_instances(self, processor, mock_pacs_storage, mock_uploader):
        """Process batch processes all instances."""
        mock_pacs_storage.get_pending_uploads.return_value = [
            {
                "sop_instance_uid": generate_uid(),
                "storage_path": "a/b/c.dcm",
                "accession_number": "ACC1",
                "upload_attempt_count": 0,
            },
            {
                "sop_instance_uid": generate_uid(),
                "storage_path": "d/e/f.dcm",
                "accession_number": "ACC2",
                "upload_attempt_count": 0,
            },
        ]
        mock_uploader.upload_dicom.return_value = True
        mo = mock_open(read_data=b"dicom data")

        with patch.object(Path, "exists", return_value=True), patch("builtins.open", mo):
            result = processor.process_batch(limit=10)

        assert result == 2
        assert mock_uploader.upload_dicom.call_count == 2

    def test_upload_instance_success(self, processor, mock_pacs_storage, mock_mwl_storage, mock_uploader):
        """Upload processor: Upload instance success."""
        sop_instance_uid = generate_uid()
        instance = {
            "sop_instance_uid": sop_instance_uid,
            "storage_path": "ab/cd/file.dcm",
            "accession_number": "ACC123",
            "upload_attempt_count": 0,
        }
        mock_mwl_storage.get_source_attributes.return_value = ("ACTION123", "https://example.com")
        mock_uploader.upload_dicom.return_value = True

        mo = mock_open(read_data=b"dicom data")
        with patch.object(Path, "exists", return_value=True), patch("builtins.open", mo):
            result = processor.upload_instance(instance)

        assert result is True
        mock_pacs_storage.mark_upload_started.assert_called_once_with(sop_instance_uid)
        mock_pacs_storage.mark_upload_complete.assert_called_once_with(sop_instance_uid)
        mock_uploader.upload_dicom.assert_called_once_with(sop_instance_uid, mo(), ("ACTION123", "https://example.com"))

    def test_upload_instance_file_not_found(self, processor, mock_pacs_storage):
        """Upload processor: Upload instance file not found."""
        sop_instance_uid = generate_uid()
        instance = {
            "sop_instance_uid": sop_instance_uid,
            "storage_path": "missing/file.dcm",
            "accession_number": "ACC123",
            "upload_attempt_count": 0,
        }

        with patch.object(Path, "exists", return_value=False):
            result = processor.upload_instance(instance)

        assert result is False
        mock_pacs_storage.mark_upload_started.assert_called_once()
        mock_pacs_storage.mark_upload_failed.assert_called_once()
        args = mock_pacs_storage.mark_upload_failed.call_args
        assert args[0][0] == sop_instance_uid
        assert "not found" in args[0][1]

    def test_upload_instance_uses_stored_source_attributes(
        self, processor, mock_pacs_storage, mock_mwl_storage, mock_uploader
    ):
        """Upload uses action/source attributes stored on the instance."""
        sop_instance_uid = generate_uid()
        instance = {
            "sop_instance_uid": sop_instance_uid,
            "storage_path": "ab/cd/file.dcm",
            "accession_number": "ACC123",
            "upload_attempt_count": 0,
            "source_message_id": "ACTION123",
            "source_system_url": "https://example.com",
        }
        mock_uploader.upload_dicom.return_value = True

        mo = mock_open(read_data=b"dicom data")
        with patch.object(Path, "exists", return_value=True), patch("builtins.open", mo):
            result = processor.upload_instance(instance)

        assert result is True
        mock_mwl_storage.get_source_attributes.assert_not_called()
        mock_uploader.upload_dicom.assert_called_once_with(sop_instance_uid, mo(), ("ACTION123", "https://example.com"))

    def test_upload_instance_falls_back_to_worklist_source_attributes(
        self, processor, mock_pacs_storage, mock_mwl_storage, mock_uploader
    ):
        """Upload falls back to worklist when instance has no stored action."""
        sop_instance_uid = generate_uid()
        instance = {
            "sop_instance_uid": sop_instance_uid,
            "storage_path": "ab/cd/file.dcm",
            "accession_number": "ACC123",
            "upload_attempt_count": 0,
            "source_message_id": None,
            "source_system_url": None,
        }
        mock_mwl_storage.get_source_attributes.return_value = ("ACTION123", "https://example.com")
        mock_uploader.upload_dicom.return_value = True

        mo = mock_open(read_data=b"dicom data")
        with patch.object(Path, "exists", return_value=True), patch("builtins.open", mo):
            result = processor.upload_instance(instance)

        assert result is True
        mock_mwl_storage.get_source_attributes.assert_called_once_with("ACC123")
        mock_uploader.upload_dicom.assert_called_once_with(sop_instance_uid, mo(), ("ACTION123", "https://example.com"))

    def test_upload_instance_upload_failure(self, processor, mock_pacs_storage, mock_mwl_storage, mock_uploader):
        """Upload processor: Upload instance upload failure."""
        instance = {
            "sop_instance_uid": generate_uid(),
            "storage_path": "ab/cd/file.dcm",
            "accession_number": "ACC123",
            "upload_attempt_count": 1,
        }
        mock_mwl_storage.get_source_attributes.return_value = None
        mock_uploader.upload_dicom.return_value = False

        mo = mock_open(read_data=b"dicom data")
        with patch.object(Path, "exists", return_value=True), patch("builtins.open", mo):
            result = processor.upload_instance(instance)

        assert result is False
        mock_pacs_storage.mark_upload_failed.assert_called_once()
        # attempt_count was 1, now 2, not permanent yet (max_retries=3)
        assert mock_pacs_storage.mark_upload_failed.call_args[1]["permanent"] is False

    def test_upload_instance_handles_exception(self, processor, mock_pacs_storage):
        """Upload processor: Upload instance handles exception."""
        instance = {
            "sop_instance_uid": generate_uid(),
            "storage_path": "ab/cd/file.dcm",
            "accession_number": "ACC123",
            "upload_attempt_count": 0,
        }

        with patch.object(Path, "exists", side_effect=Exception("Disk error")):
            result = processor.upload_instance(instance)

        assert result is False
        mock_pacs_storage.mark_upload_failed.assert_called_once()
        args = mock_pacs_storage.mark_upload_failed.call_args
        assert "Unexpected error" in args[0][1]

    def test_upload_uses_stored_source_attributes_after_worklist_deleted(self, tmp_path, mock_uploader):
        """Regression: emulated test items may be deleted before upload runs.

        Store an instance with action/source attributes, delete the originating
        worklist item (as the in-process emulator does), then process the real
        pending-upload row from the database. Upload must receive the saved
        action/source attributes, not a missing worklist lookup.
        """
        pacs_storage = PACSStorage(str(tmp_path / "pacs.db"), str(tmp_path / "storage"))
        mwl_storage = MWLStorage(str(tmp_path / "worklist.db"))
        accession_number = "ACC123"
        action_id = "action-12345"
        source_system_url = "https://example.run-breast-screening.nhs.uk"
        sop_instance_uid = generate_uid()

        mwl_storage.store_worklist_item(
            WorklistItem(
                accession_number=accession_number,
                modality="MG",
                patient_birth_date="19900202",
                patient_id="999123456",
                patient_name="SMITH^JANE",
                scheduled_date="20240615",
                scheduled_time="101500",
                status="SCHEDULED",
                source_message_id=action_id,
                source_system_url=source_system_url,
                is_internal_test_item=True,
            )
        )

        pacs_storage.store_instance(
            sop_instance_uid,
            b"dicom-data",
            {
                "accession_number": accession_number,
                "patient_id": "999123456",
                "patient_name": "SMITH^JANE",
                "source_message_id": action_id,
                "source_system_url": source_system_url,
            },
            source_aet="SMOKE_TEST_AET",
        )

        # Emulate-modality path deletes the temporary worklist item after C-STORE.
        mwl_storage.delete_worklist_item(accession_number)
        assert mwl_storage.get_source_attributes(accession_number) == (None, None)

        processor = UploadProcessor(pacs_storage=pacs_storage, mwl_storage=mwl_storage, uploader=mock_uploader)
        mock_uploader.upload_dicom.return_value = True

        pending = pacs_storage.get_pending_uploads(limit=10, max_retries=3)
        assert len(pending) == 1
        assert pending[0]["source_message_id"] == action_id
        assert pending[0]["source_system_url"] == source_system_url

        result = processor.upload_instance(pending[0])

        assert result is True
        mock_uploader.upload_dicom.assert_called_once()
        assert mock_uploader.upload_dicom.call_args.args[0] == sop_instance_uid
        assert mock_uploader.upload_dicom.call_args.args[2] == (action_id, source_system_url)
        assert pacs_storage.get_instance(sop_instance_uid)["upload_status"] == "COMPLETE"


class TestBackoff:
    def test_backoff_increases_on_failure(self, processor, mock_pacs_storage, mock_uploader):
        """Backoff increases on failure."""
        mock_pacs_storage.get_pending_uploads.return_value = [
            {
                "sop_instance_uid": generate_uid(),
                "storage_path": "a/b.dcm",
                "accession_number": None,
                "upload_attempt_count": 0,
            },
        ]
        mock_uploader.upload_dicom.return_value = False

        mo = mock_open(read_data=b"dicom data")
        with patch.object(Path, "exists", return_value=True), patch("builtins.open", mo):
            processor.process_batch()

        assert processor.backoff_delay == 1.0

    def test_backoff_capped_at_max(self, mock_pacs_storage, mock_mwl_storage, mock_uploader):
        """Backoff capped at max."""
        processor = UploadProcessor(
            pacs_storage=mock_pacs_storage,
            mwl_storage=mock_mwl_storage,
            uploader=mock_uploader,
            initial_backoff=10.0,
            max_backoff=30.0,
            backoff_multiplier=2.0,
        )
        mock_pacs_storage.get_pending_uploads.return_value = [
            {
                "sop_instance_uid": generate_uid(),
                "storage_path": "a/b.dcm",
                "accession_number": None,
                "upload_attempt_count": 0,
            },
        ]
        mock_uploader.upload_dicom.return_value = False

        mo = mock_open(read_data=b"dicom data")
        with patch.object(Path, "exists", return_value=True), patch("builtins.open", mo):
            processor.process_batch()
            assert processor.backoff_delay == 10.0

            processor.process_batch()
            assert processor.backoff_delay == 20.0

            processor.process_batch()
            assert processor.backoff_delay == 30.0  # Capped at max

            processor.process_batch()
            assert processor.backoff_delay == 30.0  # Still capped
