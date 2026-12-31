import logging
from datetime import datetime

from pydicom.dataset import Dataset
from pydicom.valuerep import DA, TM
from pynetdicom.events import Event
from pynetdicom.sop_class import ModalityPerformedProcedureStep  # pyright: ignore[reportAttributeAccessIssue]

from services.dicom import DUPLICATE_SOP_INSTANCE, INVALID_ATTRIBUTE, MISSING_ATTRIBUTE, PROCESSING_FAILURE, SUCCESS
from services.mwl import MWLStatus
from services.mwl.procedure_step_notifier import ProcedureStepNotifier
from services.storage import MWLStorage

logger = logging.getLogger(__name__)


class NCreate:
    def __init__(self, storage: MWLStorage, notifier: ProcedureStepNotifier | None = None):
        self.storage = storage
        self.notifier = notifier or ProcedureStepNotifier()

    def call(self, event: Event) -> tuple[int, Dataset | None]:
        """Handle N-CREATE request for MPPS.

        Sent once the modality has accepted the first image of a procedure.
        """
        ds = Dataset()
        try:
            req = event.request

            affected_sop_instance_uid = getattr(req, "AffectedSOPInstanceUID", None)

            if affected_sop_instance_uid is None:
                return INVALID_ATTRIBUTE, None

            if self.storage.mpps_instance_exists(affected_sop_instance_uid):
                return DUPLICATE_SOP_INSTANCE, None

            attr_list = event.attribute_list
            status = getattr(attr_list, "PerformedProcedureStepStatus", None)

            if not status:
                logger.warning("MPPS N-CREATE: Missing PerformedProcedureStepStatus in request")
                return MISSING_ATTRIBUTE, None

            if status.upper() != MWLStatus.IN_PROGRESS.value:
                logger.warning("MPPS N-CREATE: Invalid PerformedProcedureStepStatus value: %s", status)
                return INVALID_ATTRIBUTE, None

            ds.SOPClassUID = ModalityPerformedProcedureStep
            ds.SOPInstanceUID = affected_sop_instance_uid
            ds.update(attr_list)

            scheduled_step_sequence = getattr(attr_list, "ScheduledStepAttributesSequence", [])
            if len(scheduled_step_sequence) == 0:
                logger.warning("MPPS N-CREATE: Missing ScheduledStepAttributesSequence in request")
                return MISSING_ATTRIBUTE, None

            sps = attr_list.ScheduledStepAttributesSequence[0]
            accession_number = sps.get("AccessionNumber")

            logger.info("MPPS N-CREATE: First image accepted for Accession Number: %s", accession_number)

            if not accession_number:
                # An unscheduled procedure (patient registered on the modality): nothing to tie it to.
                logger.warning("MPPS N-CREATE: No Accession Number, acknowledging unscheduled procedure")
            elif source_message_id := self.storage.update_status(
                accession_number, MWLStatus.IN_PROGRESS.value, ds.SOPInstanceUID
            ):
                logger.info("Worklist item updated: %s -> %s", accession_number, MWLStatus.IN_PROGRESS.value)
                _, source_system_url = self.storage.get_source_attributes(accession_number)
                self.notifier.notify_in_background(
                    source_message_id,
                    MWLStatus.IN_PROGRESS.value,
                    ds.SOPInstanceUID,
                    self._started_at(attr_list),
                    base_url=source_system_url,
                )
            else:
                logger.warning("Could not find accession %s in database", accession_number)

        except Exception as e:
            logger.error("Error in handle_create: %s", str(e), exc_info=True)
            return PROCESSING_FAILURE, None

        # Anything other than success makes the modality abort, mark the step as failed, retry it
        # (which we would then reject as a duplicate) and never send the N-SET. So once the
        # request is well-formed, acknowledge it even if we could not use it.
        logger.info("MPPS N-CREATE successful, returning dataset")
        return SUCCESS, ds

    def _started_at(self, attr_list: Dataset) -> str | None:
        """The modality's own start timestamp as ISO 8601, if it sent one."""
        try:
            date = DA(attr_list.get("PerformedProcedureStepStartDate"))
            time = TM(attr_list.get("PerformedProcedureStepStartTime"))
        except ValueError:
            logger.warning("Ignoring malformed procedure step start date/time")
            return None
        if not date:
            return None
        if not time:
            return date.isoformat()
        return datetime.combine(date, time).isoformat(timespec="seconds")
