from unittest.mock import patch

import requests

from services.mwl.procedure_step_notifier import ProcedureStepNotifier

MODULE = "services.mwl.procedure_step_notifier"
HEADERS = {"Authorization": "Bearer test-token"}


@patch(f"{MODULE}.auth_headers", return_value=HEADERS)
class TestNotify:
    @patch(f"{MODULE}.requests.patch")
    def test_reports_the_step_to_the_cloud_api(self, mock_patch, _auth):
        mock_patch.return_value.status_code = 200

        notifier = ProcedureStepNotifier(api_endpoint="http://api.example")
        assert notifier.notify("action-123", "IN PROGRESS", "1.2.3", "2026-12-16T10:42:00") is True

        args, kwargs = mock_patch.call_args
        assert args[0] == "http://api.example/action-123/procedure-step"
        assert kwargs["json"] == {
            "status": "IN PROGRESS",
            "mpps_instance_uid": "1.2.3",
            "started_at": "2026-12-16T10:42:00",
        }
        assert kwargs["headers"] == HEADERS
        assert kwargs["timeout"] == 5

    @patch(f"{MODULE}.requests.patch")
    def test_reports_to_the_source_system_when_given_a_base_url(self, mock_patch, _auth):
        mock_patch.return_value.status_code = 200

        notifier = ProcedureStepNotifier(api_endpoint="http://api.example/api/v1/dicom")
        notifier.notify("action-123", "IN PROGRESS", "1.2.3", None, base_url="https://other.example")

        assert mock_patch.call_args.args[0] == "https://other.example/api/v1/dicom/action-123/procedure-step"

    @patch(f"{MODULE}.requests.patch")
    def test_notify_in_background_reports_off_the_calling_thread(self, mock_patch, _auth):
        mock_patch.return_value.status_code = 200

        notifier = ProcedureStepNotifier(api_endpoint="http://api.example")
        thread = notifier.notify_in_background("action-123", "IN PROGRESS", "1.2.3", None)
        thread.join(timeout=5)

        assert not thread.is_alive()
        assert mock_patch.call_args.args[0] == "http://api.example/action-123/procedure-step"

    @patch(f"{MODULE}.requests.patch")
    def test_returns_false_on_non_200(self, mock_patch, _auth):
        mock_patch.return_value.status_code = 404
        mock_patch.return_value.text = "not found"

        notifier = ProcedureStepNotifier(api_endpoint="http://api.example")
        assert notifier.notify("action-123", "IN PROGRESS", "1.2.3", None) is False

    @patch(f"{MODULE}.requests.patch")
    def test_returns_false_on_request_exception(self, mock_patch, _auth):
        mock_patch.side_effect = requests.exceptions.ConnectionError("no route")

        notifier = ProcedureStepNotifier(api_endpoint="http://api.example")
        assert notifier.notify("action-123", "IN PROGRESS", "1.2.3", None) is False
