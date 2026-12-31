import logging
import os
import platform
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock, patch

from pynetdicom import evt

from server import MWLServer, PACSServer, _clear_calling_aet, _log_rejected_calling_aet, _record_calling_aet
from telemetry import configure_telemetry


def _log_record(attributes: dict | None = None) -> SimpleNamespace:
    return SimpleNamespace(log_record=SimpleNamespace(attributes={} if attributes is None else attributes))


class TestConfigureTelemetry:
    def test_is_noop_without_connection_string(self, monkeypatch):
        """Telemetry should not be configured when no connection string is set."""
        monkeypatch.delenv("APPLICATIONINSIGHTS_CONNECTION_STRING", raising=False)
        monkeypatch.delenv("OTEL_SERVICE_NAME", raising=False)

        with patch("azure.monitor.opentelemetry.configure_azure_monitor") as mock_configure:
            configure_telemetry()

        mock_configure.assert_not_called()
        assert "OTEL_SERVICE_NAME" not in os.environ

    def test_configures_azure_monitor_with_service_name(self, monkeypatch):
        """When a connection string is present, configure Azure Monitor and set service name."""
        monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", "InstrumentationKey=test")
        monkeypatch.delenv("OTEL_SERVICE_NAME", raising=False)

        with patch("azure.monitor.opentelemetry.configure_azure_monitor") as mock_configure:
            configure_telemetry(service_name="mwl-server", ae_title="RUBIE_MWL_PROD")

        mock_configure.assert_called_once()
        kwargs = mock_configure.call_args.kwargs
        assert kwargs["resource"].attributes["ae_title"] == "RUBIE_MWL_PROD"
        assert kwargs["resource"].attributes["service.instance.id"] == platform.node()
        assert len(kwargs["span_processors"]) == 1
        assert len(kwargs["log_record_processors"]) == 1
        assert os.environ["OTEL_SERVICE_NAME"] == "mwl-server"

    def test_sets_service_instance_id_to_hostname(self, monkeypatch):
        """cloud_RoleInstance/AppRoleInstance should remain the machine hostname."""
        monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", "InstrumentationKey=test")
        monkeypatch.delenv("OTEL_SERVICE_INSTANCE_ID", raising=False)

        with patch("azure.monitor.opentelemetry.configure_azure_monitor") as mock_configure:
            configure_telemetry(service_name="pacs-server")

        resource = mock_configure.call_args.kwargs["resource"]
        assert resource.attributes["service.instance.id"] == platform.node()

    def test_service_instance_id_env_override(self, monkeypatch):
        """Allow an explicit instance ID override for hosted deployments."""
        monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", "InstrumentationKey=test")
        monkeypatch.setenv("OTEL_SERVICE_INSTANCE_ID", "arc-host-01")

        with patch("azure.monitor.opentelemetry.configure_azure_monitor") as mock_configure:
            configure_telemetry()

        resource = mock_configure.call_args.kwargs["resource"]
        assert resource.attributes["service.instance.id"] == "arc-host-01"

    def test_stamps_ae_title_and_calling_aet_on_logs_and_spans(self, monkeypatch):
        """Gateway AE title and requesting AE title should appear as custom dimensions."""
        import telemetry

        monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", "InstrumentationKey=test")

        with patch("azure.monitor.opentelemetry.configure_azure_monitor") as mock_configure:
            configure_telemetry(service_name="mwl-server", ae_title="RUBIE_MWL_PROD")

        span_processor = mock_configure.call_args.kwargs["span_processors"][0]
        log_record_processor = mock_configure.call_args.kwargs["log_record_processors"][0]

        token = telemetry.calling_aet.set("MODALITY_AE_1")
        try:
            span = MagicMock()
            span_processor.on_start(span, None)
            span.set_attribute.assert_any_call("ae_title", "RUBIE_MWL_PROD")
            span.set_attribute.assert_any_call("calling_aet", "MODALITY_AE_1")

            record = _log_record()
            log_record_processor.on_emit(record)
            assert record.log_record.attributes == {
                "ae_title": "RUBIE_MWL_PROD",
                "calling_aet": "MODALITY_AE_1",
            }
        finally:
            telemetry.calling_aet.reset(token)

    def test_calling_aet_omitted_when_not_set(self, monkeypatch):
        import telemetry

        monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", "InstrumentationKey=test")

        with patch("azure.monitor.opentelemetry.configure_azure_monitor") as mock_configure:
            configure_telemetry(service_name="pacs-server", ae_title="RUBIE_PACS_PROD")

        span_processor = mock_configure.call_args.kwargs["span_processors"][0]
        log_record_processor = mock_configure.call_args.kwargs["log_record_processors"][0]

        token = telemetry.calling_aet.set(None)
        try:
            span = MagicMock()
            span_processor.on_start(span, None)
            span.set_attribute.assert_called_once_with("ae_title", "RUBIE_PACS_PROD")

            record = _log_record()
            log_record_processor.on_emit(record)
            assert record.log_record.attributes == {"ae_title": "RUBIE_PACS_PROD"}
        finally:
            telemetry.calling_aet.reset(token)

    def test_does_not_set_service_name_when_none(self, monkeypatch):
        monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", "InstrumentationKey=test")
        monkeypatch.delenv("OTEL_SERVICE_NAME", raising=False)

        with patch("azure.monitor.opentelemetry.configure_azure_monitor"):
            configure_telemetry()

        assert "OTEL_SERVICE_NAME" not in os.environ

    def test_does_not_override_existing_service_name(self, monkeypatch):
        """An existing OTEL_SERVICE_NAME takes precedence over the default."""
        monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", "InstrumentationKey=test")
        monkeypatch.setenv("OTEL_SERVICE_NAME", "custom-name")

        with patch("azure.monitor.opentelemetry.configure_azure_monitor"):
            configure_telemetry(service_name="mwl")

        assert os.environ["OTEL_SERVICE_NAME"] == "custom-name"


class TestServerRecordsCallingAet:
    def test_pacs_server_registers_calling_aet_handlers(self):
        mock_ae = MagicMock()
        with (
            patch("server.AE", return_value=mock_ae) as mock_ae_class,
            patch("server.PACSStorage"),
            patch("server.MWLStorage"),
        ):
            subject = PACSServer("AET", 11112, "/tmp", "/tmp/db.sqlite", block=False)
            subject.start()

        mock_ae_class.assert_called_once_with(ae_title="AET")
        handlers = mock_ae.start_server.call_args.kwargs["evt_handlers"]
        assert handlers[0] == (evt.EVT_ACCEPTED, _record_calling_aet)
        assert handlers[1] == (evt.EVT_REJECTED, _log_rejected_calling_aet)
        assert handlers[2] == (evt.EVT_RELEASED, _clear_calling_aet)
        assert handlers[3] == (evt.EVT_ABORTED, _clear_calling_aet)
        assert handlers[4][0] == evt.EVT_C_ECHO
        assert handlers[5][0] == evt.EVT_C_STORE

    def test_mwl_server_registers_calling_aet_handlers(self):
        mock_ae = MagicMock()
        with patch("server.AE", return_value=mock_ae) as mock_ae_class, patch("server.MWLStorage"):
            subject = MWLServer("AET", 11113, "/tmp/db.sqlite", block=False)
            subject.start()

        mock_ae_class.assert_called_once_with(ae_title="AET")
        handlers = mock_ae.start_server.call_args.kwargs["evt_handlers"]
        assert handlers[0] == (evt.EVT_ACCEPTED, _record_calling_aet)
        assert handlers[1] == (evt.EVT_REJECTED, _log_rejected_calling_aet)
        assert handlers[2] == (evt.EVT_RELEASED, _clear_calling_aet)
        assert handlers[3] == (evt.EVT_ABORTED, _clear_calling_aet)
        assert handlers[4][0] == evt.EVT_C_ECHO
        assert handlers[5][0] == evt.EVT_C_FIND
        assert handlers[6][0] == evt.EVT_N_CREATE
        assert handlers[7][0] == evt.EVT_N_SET

    def test_record_and_clear_calling_aet(self):
        import telemetry

        token = telemetry.calling_aet.set(None)
        try:
            event = cast(
                "evt.Event",
                SimpleNamespace(assoc=SimpleNamespace(requestor=SimpleNamespace(ae_title=b"MODALITY1   "))),
            )
            _record_calling_aet(event)
            assert telemetry.calling_aet.get() == "MODALITY1"

            event = cast(
                "evt.Event",
                SimpleNamespace(assoc=SimpleNamespace(requestor=SimpleNamespace(ae_title="MODALITY1"))),
            )
            _record_calling_aet(event)
            assert telemetry.calling_aet.get() == "MODALITY1"

            _clear_calling_aet(event)
            assert telemetry.calling_aet.get() is None
        finally:
            telemetry.calling_aet.reset(token)

    def test_log_rejected_calling_aet_resets_context(self, caplog):
        import telemetry

        token = telemetry.calling_aet.set(None)
        try:
            event = cast(
                "evt.Event",
                SimpleNamespace(assoc=SimpleNamespace(requestor=SimpleNamespace(ae_title=b"UNKNOWN_AE  "))),
            )
            with caplog.at_level(logging.WARNING, logger="server"):
                _log_rejected_calling_aet(event)

            assert "UNKNOWN_AE" in caplog.text
            assert telemetry.calling_aet.get() is None
        finally:
            telemetry.calling_aet.reset(token)
