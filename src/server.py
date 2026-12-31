"""PACS and MWL DICOM Servers

Provides:
- C-STORE SCP (Service Class Provider) for receiving DICOM images (PACS)
- C-FIND SCP for modality worklist management (MWL)
"""

import logging

import pydicom.uid as dicom_uid
from pynetdicom import AE, evt
from pynetdicom.sop_class import (
    DigitalMammographyXRayImageStorageForPresentation,  # type: ignore[attr-defined]
    DigitalMammographyXRayImageStorageForProcessing,  # type: ignore[attr-defined]
    ModalityPerformedProcedureStep,  # type: ignore[attr-defined]
    ModalityWorklistInformationFind,  # type: ignore[attr-defined]
    Verification,  # type: ignore[attr-defined]
)

from services.dicom.c_echo import CEcho
from services.dicom.c_store import CStore
from services.mwl.c_find import CFind
from services.mwl.n_create import NCreate
from services.mwl.n_set import NSet
from services.storage import MWLStorage, PACSStorage
from telemetry import calling_aet

logger = logging.getLogger(__name__)


def _restrict_calling_aets(ae: AE, allowed_calling_aets: list[str]):
    """Reject associations from calling AE titles outside the allow list."""
    if allowed_calling_aets:
        ae.require_calling_aet = allowed_calling_aets
        logger.info(f"Accepting associations only from calling AE titles: {', '.join(allowed_calling_aets)}")
    else:
        logger.info("Accepting associations from any calling AE title")


def _calling_aet_from_event(event: evt.Event) -> str:
    ae_title = event.assoc.requestor.ae_title
    if isinstance(ae_title, bytes):
        ae_title = ae_title.decode("ascii", errors="ignore")
    return str(ae_title).strip()


def _record_calling_aet(event: evt.Event) -> None:
    calling_aet.set(_calling_aet_from_event(event))


def _clear_calling_aet(event: evt.Event) -> None:
    calling_aet.set(None)


def _log_rejected_calling_aet(event: evt.Event) -> None:
    """Tag and log rejected associations so unknown callers are queryable."""
    token = calling_aet.set(_calling_aet_from_event(event))
    try:
        logger.warning(f"Rejecting association from calling AE title: {calling_aet.get()}")
    finally:
        calling_aet.reset(token)


class PACSServer:
    """DICOM PACS Server with C-STORE support."""

    def __init__(
        self,
        ae_title: str = "SCREENING_PACS",
        port: int = 4244,
        storage_path: str = "/var/lib/pacs/storage",
        db_path: str = "/var/lib/pacs/pacs.db",
        block: bool = True,
        mwl_db_path: str = "/var/lib/pacs/worklist.db",
        allowed_calling_aets: list[str] | None = None,
    ):
        """
        Initialize PACS server.

        Args:
            ae_title: Application Entity title
            port: Port to listen on
            storage_path: Directory for DICOM file storage
            db_path: Path to SQLite database
            mwl_db_path: Path to the MWL SQLite database (for failure notification lookups)
            allowed_calling_aets: Calling AE titles to accept associations from
        """
        self.ae_title = ae_title
        self.port = port
        self.storage = PACSStorage(db_path, storage_path)
        self.mwl_storage = MWLStorage(mwl_db_path)
        self.ae = None
        self.block = block
        self.allowed_calling_aets = allowed_calling_aets or []

    def start(self):
        """Start the PACS server and listen for incoming connections."""
        logger.info(f"Starting PACS server: {self.ae_title} on port {self.port}")

        transfer_syntaxes = [
            dicom_uid.JPEGLosslessSV1,  # Hologic preferred
            dicom_uid.ExplicitVRLittleEndian,
            dicom_uid.ImplicitVRLittleEndian,
            dicom_uid.ExplicitVRBigEndian,
            dicom_uid.JPEGLSLossless,
            dicom_uid.JPEG2000Lossless,
        ]
        self.ae = AE(ae_title=self.ae_title)
        _restrict_calling_aets(self.ae, self.allowed_calling_aets)
        self.ae.add_supported_context(Verification)
        self.ae.add_supported_context(DigitalMammographyXRayImageStorageForPresentation, transfer_syntaxes)
        self.ae.add_supported_context(DigitalMammographyXRayImageStorageForProcessing, transfer_syntaxes)

        handlers = [
            (evt.EVT_ACCEPTED, _record_calling_aet),
            (evt.EVT_REJECTED, _log_rejected_calling_aet),
            (evt.EVT_RELEASED, _clear_calling_aet),
            (evt.EVT_ABORTED, _clear_calling_aet),
            (evt.EVT_C_ECHO, CEcho().call),
            (evt.EVT_C_STORE, CStore(self.storage, mwl_storage=self.mwl_storage).call),
        ]

        logger.info(f"PACS server listening on 0.0.0.0:{self.port}")
        logger.info(f"Storage: {self.storage.storage_root}")
        logger.info(f"Database: {self.storage.db_path}")

        self.ae.start_server(("0.0.0.0", self.port), block=self.block, evt_handlers=handlers)  # type: ignore

    def stop(self):
        """Stop the PACS server."""
        if self.ae:
            logger.info("Stopping PACS server")
            self.ae.shutdown()
        self.storage.close()


class MWLServer:
    """DICOM Modality Worklist server with C-FIND support."""

    def __init__(
        self,
        ae_title: str = "MWL_SCP",
        port: int = 4243,
        db_path: str = "/var/lib/pacs/worklist.db",
        block: bool = True,
        allowed_calling_aets: list[str] | None = None,
    ):
        """
        Initialize MWL server.

        Args:
            ae_title: Application Entity Title
            port: Port to listen on
            db_path: Path to SQLite worklist database
            block: Whether to block when starting server
            allowed_calling_aets: Calling AE titles to accept associations from
        """
        self.ae_title = ae_title
        self.port = port
        self.storage = MWLStorage(db_path)
        self.ae = None
        self.block = block
        self.allowed_calling_aets = allowed_calling_aets or []

    def start(self):
        """Start the MWL server."""
        logger.info(f"Starting MWL server: {self.ae_title} on port {self.port}")

        self.ae = AE(ae_title=self.ae_title)
        _restrict_calling_aets(self.ae, self.allowed_calling_aets)
        self.ae.add_supported_context(Verification)
        self.ae.add_supported_context(ModalityWorklistInformationFind)
        self.ae.add_supported_context(ModalityPerformedProcedureStep)

        handlers = [
            (evt.EVT_ACCEPTED, _record_calling_aet),
            (evt.EVT_REJECTED, _log_rejected_calling_aet),
            (evt.EVT_RELEASED, _clear_calling_aet),
            (evt.EVT_ABORTED, _clear_calling_aet),
            (evt.EVT_C_ECHO, CEcho().call),
            (evt.EVT_C_FIND, CFind(self.storage).call),
            (evt.EVT_N_CREATE, NCreate(self.storage).call),
            (evt.EVT_N_SET, NSet(self.storage).call),
        ]

        logger.info(f"MWL server listening on 0.0.0.0:{self.port}")
        logger.info(f"Database: {self.storage.db_path}")

        self.ae.start_server(("0.0.0.0", self.port), block=self.block, evt_handlers=handlers)  # type: ignore

    def stop(self):
        """Stop the MWL server."""
        if self.ae:
            logger.info("Stopping MWL server")
            self.ae.shutdown()
