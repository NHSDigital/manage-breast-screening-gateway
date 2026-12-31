"""Notifier for Modality Performed Procedure Step (MPPS) events.

Tells the Rubie API when the modality reports a change in a procedure step.
"""

import logging
import threading

import requests

import config
from services.dicom.cloud_api_auth import auth_headers

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 5


class ProcedureStepNotifier:
    def __init__(
        self, api_endpoint: str | None = None, timeout: int = DEFAULT_TIMEOUT_SECONDS, verify_ssl: bool = True
    ):
        self.api_endpoint = api_endpoint or config.cloud_api_endpoint()
        self.timeout = timeout
        self.verify_ssl = verify_ssl

    def notify_in_background(
        self,
        source_message_id: str,
        status: str,
        mpps_instance_uid: str,
        started_at: str | None,
        base_url: str | None = None,
    ) -> threading.Thread:
        """Report the step without holding up the DICOM response."""
        thread = threading.Thread(
            target=self.notify,
            args=(source_message_id, status, mpps_instance_uid, started_at, base_url),
            daemon=True,
        )
        thread.start()
        return thread

    def notify(
        self,
        source_message_id: str,
        status: str,
        mpps_instance_uid: str,
        started_at: str | None,
        base_url: str | None = None,
    ) -> bool:
        """Report the step to the Rubie instance that created the worklist item (base_url), or the default."""
        api_endpoint = config.cloud_api_endpoint(base_url) if base_url else self.api_endpoint
        try:
            logger.info(f"Reporting procedure step {status} for action {source_message_id}")

            response = requests.patch(
                f"{api_endpoint}/{source_message_id}/procedure-step",
                json={"status": status, "mpps_instance_uid": mpps_instance_uid, "started_at": started_at},
                timeout=self.timeout,
                verify=self.verify_ssl,
                headers=auth_headers(),
            )

            if response.status_code == 200:
                logger.info(f"Procedure step {status} reported for action {source_message_id}")
                return True
            else:
                logger.error(
                    f"Failed to report procedure step for {source_message_id}: "
                    f"status {response.status_code}, body: {response.text}"
                )
                return False

        except requests.exceptions.Timeout:
            logger.error(f"Timeout reporting procedure step for {source_message_id} after {self.timeout}s")
            return False
        except requests.exceptions.RequestException as e:
            logger.error(f"Error reporting procedure step for {source_message_id}: {e}", exc_info=True)
            return False
