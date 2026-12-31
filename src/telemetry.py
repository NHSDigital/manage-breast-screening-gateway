import logging
import os
import platform
from contextvars import ContextVar
from typing import cast

logger = logging.getLogger(__name__)

# DICOM calling AE title for the active association (set per pynetdicom thread).
calling_aet: ContextVar[str | None] = ContextVar("calling_aet", default=None)

# Suppress verbose logging from OpenTelemetry and Azure Monitor libraries
for package_name in [
    "azure.monitor.opentelemetry",
    "azure.core.pipeline.policies.http_logging_policy",
]:
    package_logger = logging.getLogger(package_name)
    package_logger.setLevel(logging.WARNING)


def _telemetry_configuration(ae_title: str | None = None) -> dict:
    """Build OpenTelemetry options for Azure Monitor resource/trace enrichment.

    - Sets ``service.instance.id`` to the machine hostname so App Insights
      ``cloud_RoleInstance`` / ``AppRoleInstance`` remains the hostname (OTel
      SDK 1.44+ otherwise auto-generates a random UUID per process).
    - Stamps ``ae_title`` (gateway/called AE title) and ``calling_aet``
      (per-association requesting AE title) on logs and spans so they appear as
      custom dimensions on ``traces``, ``exceptions`` and ``requests``.
    """
    from opentelemetry.context import Context
    from opentelemetry.sdk._logs import LogRecordProcessor, ReadWriteLogRecord
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import Span, SpanProcessor
    from opentelemetry.util.types import AnyValue

    class TelemetryAttributesLogRecordProcessor(LogRecordProcessor):
        def on_emit(self, log_record: ReadWriteLogRecord) -> None:
            if log_record.log_record.attributes is None:
                return
            attributes = cast("dict[str, AnyValue]", log_record.log_record.attributes)
            if ae_title:
                attributes["ae_title"] = ae_title
            current_calling_aet = calling_aet.get()
            if current_calling_aet:
                attributes["calling_aet"] = current_calling_aet

        def shutdown(self) -> None:
            pass

        def force_flush(self, timeout_millis: int = 30000) -> bool:
            return True

    class TelemetryAttributesSpanProcessor(SpanProcessor):
        def on_start(self, span: Span, parent_context: Context | None = None) -> None:
            if ae_title:
                span.set_attribute("ae_title", ae_title)
            current_calling_aet = calling_aet.get()
            if current_calling_aet:
                span.set_attribute("calling_aet", current_calling_aet)

    resource_attributes: dict[str, str] = {
        "service.instance.id": os.getenv("OTEL_SERVICE_INSTANCE_ID", platform.node()),
    }
    if ae_title:
        resource_attributes["ae_title"] = ae_title

    return {
        "resource": Resource.create(resource_attributes),
        "span_processors": [TelemetryAttributesSpanProcessor()],
        "log_record_processors": [TelemetryAttributesLogRecordProcessor()],
    }


def configure_telemetry(service_name: str | None = None, ae_title: str | None = None) -> None:
    """Configure OpenTelemetry with Azure Monitor.

    If APPLICATIONINSIGHTS_CONNECTION_STRING is not set, this is a no-op,
    so local development works without any Azure configuration.

    Args:
        service_name: Identifies this service in Application Insights.
        ae_title: DICOM AE title to attach as a custom dimension on telemetry.
    """
    if not os.getenv("APPLICATIONINSIGHTS_CONNECTION_STRING"):
        return

    if service_name:
        os.environ.setdefault("OTEL_SERVICE_NAME", service_name)

    from azure.monitor.opentelemetry import configure_azure_monitor

    configure_azure_monitor(**_telemetry_configuration(ae_title))
    logger.info("Azure Monitor telemetry configured")
