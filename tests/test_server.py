from typing import cast
from unittest.mock import MagicMock, Mock, patch

from pynetdicom import evt
from pynetdicom.sop_class import (  # pyright: ignore[reportAttributeAccessIssue]
    DigitalMammographyXRayImageStorageForPresentation,
    DigitalMammographyXRayImageStorageForProcessing,
    ModalityPerformedProcedureStep,
    ModalityWorklistInformationFind,
    Verification,
)

from server import MWLServer, PACSServer


@patch(f"{PACSServer.__module__}.MWLStorage")
@patch(f"{PACSServer.__module__}.PACSStorage")
class TestPACSServer:
    def test_init(self, mock_pacs_storage, mock_mwl_storage, tmp_dir):
        """PACS server: Init."""
        subject = PACSServer(
            "Custom AE Title", 2222, tmp_dir, f"{tmp_dir}/test.db", False, mwl_db_path=f"{tmp_dir}/worklist.db"
        )

        assert subject.ae_title == "Custom AE Title"
        assert subject.port == 2222
        assert subject.storage == mock_pacs_storage.return_value
        assert subject.mwl_storage == mock_mwl_storage.return_value
        assert subject.ae is None
        assert subject.block is False

        mock_pacs_storage.assert_called_once_with(f"{tmp_dir}/test.db", tmp_dir)
        mock_mwl_storage.assert_called_once_with(f"{tmp_dir}/worklist.db")

    def test_init_defaults(self, mock_pacs_storage, mock_mwl_storage):
        """PACS server: Init defaults."""
        subject = PACSServer()

        assert subject.ae_title == "SCREENING_PACS"
        assert subject.port == 4244
        assert subject.storage == mock_pacs_storage.return_value
        assert subject.mwl_storage == mock_mwl_storage.return_value
        assert subject.ae is None
        assert subject.block is True

        mock_pacs_storage.assert_called_once_with("/var/lib/pacs/pacs.db", "/var/lib/pacs/storage")
        mock_mwl_storage.assert_called_once_with("/var/lib/pacs/worklist.db")

    @patch(f"{PACSServer.__module__}.AE")
    @patch(f"{PACSServer.__module__}.CEcho")
    @patch(f"{PACSServer.__module__}.CStore")
    def test_start(self, mock_c_store, mock_c_echo, mock_ae, _mock_pacs_storage, _mock_mwl_storage):
        """PACS server: Start."""
        subject = PACSServer()
        subject.start()

        assert subject.ae == mock_ae.return_value

        mock_ae.assert_called_once_with(ae_title="SCREENING_PACS")
        add_context_calls = [call.args[0] for call in mock_ae.return_value.add_supported_context.call_args_list]
        assert Verification in add_context_calls
        assert DigitalMammographyXRayImageStorageForPresentation in add_context_calls
        assert DigitalMammographyXRayImageStorageForProcessing in add_context_calls
        mock_ae.return_value.start_server.assert_called_once()
        args, kwargs = mock_ae.return_value.start_server.call_args
        assert args[0] == ("0.0.0.0", 4244)
        assert kwargs["block"] is True
        assert kwargs["evt_handlers"][0][0] == evt.EVT_ACCEPTED
        assert kwargs["evt_handlers"][1][0] == evt.EVT_REJECTED
        assert kwargs["evt_handlers"][2][0] == evt.EVT_RELEASED
        assert kwargs["evt_handlers"][3][0] == evt.EVT_ABORTED
        assert (evt.EVT_C_ECHO, mock_c_echo.return_value.call) in kwargs["evt_handlers"]
        assert (evt.EVT_C_STORE, mock_c_store.return_value.call) in kwargs["evt_handlers"]

    @patch(f"{PACSServer.__module__}.AE")
    def test_start_with_allowed_calling_aets(self, mock_ae, *_):
        """PACS server: Start with allowed calling AE titles."""
        subject = PACSServer(allowed_calling_aets=["MODALITY_1", "MODALITY_2"])
        subject.start()

        assert cast(Mock, subject.ae).require_calling_aet == ["MODALITY_1", "MODALITY_2"]

    @patch(f"{PACSServer.__module__}.AE")
    def test_start_without_allowed_calling_aets(self, mock_ae, *_):
        """PACS server: Start without allowed calling AE titles leaves the server open."""
        mock_ae.return_value = MagicMock(require_calling_aet=[])

        subject = PACSServer()
        subject.start()

        assert cast(Mock, subject.ae).require_calling_aet == []

    @patch(f"{PACSServer.__module__}.AE")
    def test_stop(self, *_):
        """PACS server: Stop."""
        subject = PACSServer()
        subject.start()
        subject.stop()

        cast(Mock, subject.ae).shutdown.assert_called_once()
        cast(Mock, subject.storage).close.assert_called_once()


@patch(f"{MWLServer.__module__}.MWLStorage")
class TestMWLServer:
    def test_init(self, mock_storage):
        """MWL server: Init."""
        subject = MWLServer("CUSTOM_MWL", 11112, "/custom/path/worklist.db", False)

        assert subject.ae_title == "CUSTOM_MWL"
        assert subject.port == 11112
        assert subject.storage == mock_storage.return_value
        assert subject.ae is None
        assert subject.block is False

        mock_storage.assert_called_once_with("/custom/path/worklist.db")

    def test_init_defaults(self, mock_storage):
        """MWL server: Init defaults."""
        subject = MWLServer()

        assert subject.ae_title == "MWL_SCP"
        assert subject.port == 4243
        assert subject.storage == mock_storage.return_value
        assert subject.ae is None
        assert subject.block is True

        mock_storage.assert_called_once_with("/var/lib/pacs/worklist.db")

    @patch(f"{MWLServer.__module__}.AE")
    @patch(f"{MWLServer.__module__}.CEcho")
    def test_start(self, mock_c_echo, mock_ae, _):
        """MWL server: Start."""
        subject = MWLServer()
        mock_ae_instance = MagicMock()
        mock_ae.return_value = mock_ae_instance

        subject.start()

        assert subject.ae == mock_ae_instance

        mock_ae.assert_called_once_with(ae_title="MWL_SCP")
        mock_ae_instance.add_supported_context.assert_any_call(Verification)
        mock_ae_instance.add_supported_context.assert_any_call(
            ModalityWorklistInformationFind,
        )
        mock_ae_instance.add_supported_context.assert_any_call(
            ModalityPerformedProcedureStep,
        )
        mock_ae_instance.start_server.assert_called_once()
        args, kwargs = mock_ae_instance.start_server.call_args
        assert args[0] == ("0.0.0.0", 4243)
        assert kwargs["block"] is True
        assert kwargs["evt_handlers"][0][0] == evt.EVT_ACCEPTED
        assert kwargs["evt_handlers"][1][0] == evt.EVT_REJECTED
        assert kwargs["evt_handlers"][2][0] == evt.EVT_RELEASED
        assert kwargs["evt_handlers"][3][0] == evt.EVT_ABORTED
        assert (evt.EVT_C_ECHO, mock_c_echo.return_value.call) in kwargs["evt_handlers"]
        assert len(kwargs["evt_handlers"]) == 8

    @patch(f"{MWLServer.__module__}.AE")
    def test_start_with_allowed_calling_aets(self, mock_ae, _):
        """MWL server: Start with allowed calling AE titles."""
        subject = MWLServer(allowed_calling_aets=["MODALITY_1"])
        subject.start()

        assert cast(Mock, subject.ae).require_calling_aet == ["MODALITY_1"]

    @patch(f"{MWLServer.__module__}.AE")
    def test_start_without_allowed_calling_aets(self, mock_ae, _):
        """MWL server: Start without allowed calling AE titles leaves the server open."""
        mock_ae.return_value = MagicMock(require_calling_aet=[])

        subject = MWLServer()
        subject.start()

        assert cast(Mock, subject.ae).require_calling_aet == []

    @patch(f"{MWLServer.__module__}.AE")
    def test_stop(self, *_):
        """MWL server: Stop."""
        subject = MWLServer()
        subject.start()
        subject.stop()

        cast(Mock, subject.ae).shutdown.assert_called_once()
