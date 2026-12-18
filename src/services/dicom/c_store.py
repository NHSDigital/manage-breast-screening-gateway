import logging
from io import BytesIO

from pydicom import Dataset, dcmwrite
from pynetdicom.events import Event

from services.dicom import FAILURE, MISSING_ATTRIBUTE, REFUSED_NOT_AUTHORISED, SUCCESS
from services.dicom.image_compressor import ImageCompressor
from services.dicom.validation_failure_notifier import ValidationFailureNotifier
from services.dicom.validator import DicomValidationError, DicomValidator
from services.mwl import MWLStatus
from services.storage import InstanceExistsError, MWLStorage, PACSStorage

logger = logging.getLogger(__name__)


class CStore:
    def __init__(
        self,
        storage: PACSStorage,
        mwl_storage: MWLStorage,
        compressor: ImageCompressor | None = None,
        validator: DicomValidator | None = None,
        notifier: ValidationFailureNotifier | None = None,
    ):
        self.storage = storage
        self.mwl_storage = mwl_storage
        self.compressor = compressor or ImageCompressor()
        self.validator = validator or DicomValidator()
        self.notifier = notifier or ValidationFailureNotifier()

    def call(self, event: Event) -> int:
        try:
            ds = event.dataset
            ds.file_meta = event.file_meta

            sop_instance_uid = ds.get("SOPInstanceUID", "")
            accession_number = ds.get("AccessionNumber", "")
            patient_id = ds.get("PatientID")
            patient_name = str(ds.get("PatientName", ""))

            if not accession_number:
                logger.error("Missing AccessionNumber")
                return MISSING_ATTRIBUTE

            source_attributes = self.mwl_storage.get_source_attributes(accession_number) or (None, None)
            source_message_id, source_system_url = source_attributes

            if not source_message_id:
                logger.error(f"No worklist item found for accession number {accession_number!r}")
                return REFUSED_NOT_AUTHORISED

            if not sop_instance_uid:
                logger.error("Missing SOPInstanceUID")
                self._notify_failure(source_message_id, "Missing SOPInstanceUID")
                return MISSING_ATTRIBUTE

            if not patient_id:
                logger.error("Missing PatientID")
                self._notify_failure(source_message_id, "Missing PatientID")
                return MISSING_ATTRIBUTE

            # Validate dataset before compression
            try:
                self.validator.validate_dataset(ds)
                self.validator.validate_pixel_data(ds)
            except DicomValidationError as e:
                logger.error(f"DICOM validation failed: {e}")
                self._notify_failure(source_message_id, f"DICOM validation failed: {e}")
                return FAILURE

            # Compress dataset before storing
            compressed_ds = self.compressor.compress(ds)

            # Serialize and validate output
            dicom_bytes = self.dataset_to_bytes(compressed_ds)
            try:
                self.validator.validate_bytes(dicom_bytes)
            except DicomValidationError as e:
                logger.error(f"Serialized DICOM invalid: {e}")
                self._notify_failure(source_message_id, f"Serialized DICOM invalid: {e}")
                return FAILURE

            self.storage.store_instance(
                sop_instance_uid,
                dicom_bytes,
                {
                    "accession_number": accession_number,
                    "patient_id": patient_id,
                    "patient_name": patient_name,
                    "source_message_id": source_message_id,
                    "source_system_url": source_system_url,
                },
                event.assoc.requestor.ae_title,
            )
            self._mark_in_progress(accession_number)
            return SUCCESS

        except InstanceExistsError:
            # Instance already exists
            logger.warning(f"Instance already exists: {sop_instance_uid}")
            return SUCCESS

        except Exception as e:
            logger.error(e, exc_info=True)
            return FAILURE

    def dataset_to_bytes(self, ds: Dataset) -> bytes:
        with BytesIO() as buffer:
            # enforce_file_format=True ensures the 128-byte preamble and 'DICM' prefix are written
            dcmwrite(buffer, ds, enforce_file_format=True)
            buffer.seek(0)
            return buffer.read()

    def _mark_in_progress(self, accession_number: str) -> None:
        if not self.mwl_storage or not accession_number:
            return
        try:
            self.mwl_storage.update_status(accession_number, MWLStatus.IN_PROGRESS.value)
        except Exception as e:
            logger.error(f"Failed to mark worklist item in progress: {e}", exc_info=True)

    def _notify_failure(self, source_message_id: str, error: str) -> None:
        if self.notifier:
            self.notifier.notify(source_message_id, error)
