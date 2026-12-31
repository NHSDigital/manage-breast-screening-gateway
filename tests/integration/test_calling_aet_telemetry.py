"""Integration tests for calling AE title and hostname telemetry across pynetdicom threads."""

import logging
import platform
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from azure.monitor.opentelemetry import configure_azure_monitor as real_configure_azure_monitor
from azure.monitor.opentelemetry._constants import _ALL_SUPPORTED_INSTRUMENTED_LIBRARIES
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter

from server import MWLServer
from services.dicom.c_echo import CEcho
from telemetry import configure_telemetry

UNRELATED_LOG_MESSAGE = "unrelated main-thread log"


@pytest.mark.integration
class TestCallingAetTelemetry:
    """Verify per-association calling AE title enrichment across real DICOM associations."""

    @pytest.fixture
    def telemetry_logs(self, monkeypatch):
        """Run the real Azure Monitor configurator with in-memory/no-op exporters."""
        monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", "InstrumentationKey=test")
        monkeypatch.delenv("OTEL_SERVICE_NAME", raising=False)
        monkeypatch.delenv("OTEL_LOGS_EXPORTER", raising=False)
        monkeypatch.setenv("OTEL_TRACES_EXPORTER", "none")
        monkeypatch.setenv("OTEL_METRICS_EXPORTER", "none")
        monkeypatch.setenv("OTEL_PYTHON_DISABLED_INSTRUMENTATIONS", ",".join(_ALL_SUPPORTED_INSTRUMENTED_LIBRARIES))

        exporter = InMemoryLogRecordExporter()
        root_logger = logging.getLogger()
        original_level = root_logger.level
        root_logger.setLevel(logging.INFO)
        existing_handlers = set(root_logger.handlers)
        providers: list[LoggerProvider] = []

        def configure_without_background_tasks(**kwargs):
            return real_configure_azure_monitor(
                **kwargs,
                enable_live_metrics=False,
                enable_performance_counters=False,
            )

        with (
            patch("azure.monitor.opentelemetry.configure_azure_monitor", wraps=configure_without_background_tasks),
            patch("azure.monitor.opentelemetry.exporter.AzureMonitorLogExporter", return_value=exporter),
            patch("opentelemetry._logs.set_logger_provider", side_effect=providers.append),
            patch("azure.monitor.opentelemetry._configure.set_tracer_provider"),
            patch("azure.monitor.opentelemetry._configure.set_meter_provider"),
        ):
            configure_telemetry(service_name="mwl-server", ae_title="MWL_SCP")

        provider = providers[0]
        provider.force_flush()
        yield exporter, provider

        for handler in set(root_logger.handlers) - existing_handlers:
            root_logger.removeHandler(handler)
            handler.close()
        provider.shutdown()
        root_logger.setLevel(original_level)

    def test_concurrent_associations_tag_only_their_own_handler_logs(self, tmp_dir, telemetry_logs):
        """Each DIMSE handler sees its association's calling AET; unrelated logs have none."""
        from azure.monitor.opentelemetry.exporter._utils import _get_cloud_role_instance
        from pynetdicom import AE
        from pynetdicom.sop_class import Verification

        exporter, provider = telemetry_logs
        assert provider is not None
        assert _get_cloud_role_instance(provider.resource) == platform.node()

        # Force the test thread and both association threads to overlap inside the DIMSE handlers.
        barrier = threading.Barrier(3, timeout=10)

        def concurrent_echo(event):
            barrier.wait()
            return CEcho().call(event)

        with patch("server.CEcho", return_value=SimpleNamespace(call=concurrent_echo)):
            server = MWLServer("MWL_SCP", 0, f"{tmp_dir}/worklist.db", block=False)
            server.start()
        port = server.ae._servers[0].server_address[1]

        def send_c_echo(calling_aet: str):
            client = AE(ae_title=calling_aet)
            client.add_requested_context(Verification)
            assoc = client.associate("127.0.0.1", port, ae_title="MWL_SCP")
            try:
                assert assoc.is_established
                status = assoc.send_c_echo()
                assert status is not None and status.Status == 0x0000
            finally:
                assoc.release()

        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(send_c_echo, aet) for aet in ("MODALITY_ALPHA", "MODALITY_BETA")]
                barrier.wait()
                logging.getLogger("gateway.test").info(UNRELATED_LOG_MESSAGE)
                for future in futures:
                    future.result(timeout=15)
            logging.getLogger("gateway.test").info(UNRELATED_LOG_MESSAGE)
        finally:
            server.stop()

        assert provider.force_flush()
        exported = exporter.get_finished_logs()
        assert exported

        def attributes_of(record):
            return record.log_record.attributes or {}

        echo_logs = [r for r in exported if r.log_record.body == "Received C-ECHO request"]
        assert len(echo_logs) == 2
        assert {attributes_of(r).get("calling_aet") for r in echo_logs} == {"MODALITY_ALPHA", "MODALITY_BETA"}
        assert all(attributes_of(r).get("ae_title") == "MWL_SCP" for r in echo_logs)

        unrelated_logs = [r for r in exported if r.log_record.body == UNRELATED_LOG_MESSAGE]
        assert len(unrelated_logs) == 2
        assert all(
            "calling_aet" not in attributes_of(r) and attributes_of(r).get("ae_title") == "MWL_SCP"
            for r in unrelated_logs
        )
