"""
Consumer contract tests for the Gateway's DICOM upload API interactions.

These tests verify that the gateway's DICOMUploader sends requests that match
the Manage Breast Screening API schema (see /api/v1/openapi.json).

Pact stands up a mock provider, the real DICOMUploader makes HTTP requests
against it, and the resulting pact file describes the contract the provider
must satisfy.
"""

import io
from array import array
from pathlib import Path

import pytest
from pact import Pact, match
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian

from services.dicom.dicom_uploader import DICOMUploader

PACT_DIR = Path(__file__).parent / "pacts"
PACT_FILE = PACT_DIR / "manage-breast-screening-gateway-manage-breast-screening-api.json"
CONSUMER = "manage-breast-screening-gateway"
PROVIDER = "manage-breast-screening-api"
BOUNDARY = "pact-upload-boundary"
SUCCESS_ACTION_ID = "11111111-1111-4111-8111-111111111111"  # gitleaks:allow
SUCCESS_DESCRIPTION = "a request to upload a DICOM image"


pytestmark = pytest.mark.contract


@pytest.fixture(scope="module", autouse=True)
def clean_generated_pact():
    """Start fresh for this module only; pacts from other contract modules are left intact."""
    PACT_DIR.mkdir(parents=True, exist_ok=True)
    PACT_FILE.unlink(missing_ok=True)


@pytest.fixture
def pact():
    PACT_DIR.mkdir(parents=True, exist_ok=True)
    pact = Pact(CONSUMER, PROVIDER).with_specification("V4")
    yield pact
    pact.write_file(PACT_DIR)


def _dicom_bytes(sop_instance_uid: str) -> bytes:
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"  # gitleaks:allow
    file_meta.MediaStorageSOPInstanceUID = sop_instance_uid
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset("test.dcm", {}, file_meta=file_meta, preamble=b"\x00" * 128)
    ds.SOPInstanceUID = sop_instance_uid
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"  # gitleaks:allow
    ds.PatientID = "99912345"
    ds.AccessionNumber = "PACT000001"
    ds.StudyInstanceUID = "1.2.840.10008.5.1.4.1.1.2"  # gitleaks:allow
    ds.SeriesInstanceUID = "1.2.840.10008.5.1.4.1.1.2.1"  # gitleaks:allow
    ds.StudyDate = "20240101"
    ds.StudyTime = "120000"
    ds.StudyDescription = "MAMMOGRAPHY"
    ds.Modality = "MG"
    ds.SeriesNumber = 1
    ds.InstanceNumber = 1
    ds.ImageLaterality = "R"
    ds.ViewPosition = "CC"
    ds.PresentationIntentType = "FOR PRESENTATION"
    ds.Rows = 16
    ds.Columns = 16
    ds.BitsAllocated = 16
    ds.BitsStored = 16
    ds.HighBit = 15
    ds.PixelRepresentation = 1
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.PixelData = array("h", range(ds.Rows * ds.Columns)).tobytes()

    buf = io.BytesIO()
    ds.save_as(buf)
    return buf.getvalue()


def _multipart_dicom_body(sop_instance_uid: str, dicom_bytes: bytes) -> bytes:
    return (
        (
            f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="file"; filename="{sop_instance_uid}.dcm"\r\n\r\n'
        ).encode()
        + dicom_bytes
        + f"\r\n--{BOUNDARY}--\r\n".encode()
    )


def _success_response_body(sop_instance_uid: str):
    return {
        "study_instance_uid": match.regex("1.2.840.10008.5.1.4.1.1.2", regex=r"^[\d.]+$"),  # gitleaks:allow
        "series_instance_uid": match.regex("1.2.840.10008.5.1.4.1.1.2.1", regex=r"^[\d.]+$"),  # gitleaks:allow
        "sop_instance_uid": match.regex(sop_instance_uid, regex=r"^[\d.]+$"),
        "instance_id": match.regex(
            "00000000-0000-4000-8000-000000000000",  # gitleaks:allow
            regex=r"^[0-9a-fA-F-]{36}$",
        ),
    }


def _error_response_body(status: int, title: str, detail: str):
    return {
        "type": match.like("about:blank"),
        "title": match.like(title),
        "status": status,
        "detail": match.like(detail),
        "instance": match.like(None),
    }


class TestDICOMUploadContract:
    def test_upload_dicom_success(self, pact: Pact, local_dev_auth):
        """Contract: DICOM upload succeeds and returns created instance details."""
        action_id = SUCCESS_ACTION_ID
        sop_instance_uid = "1.2.840.113619.2.410.12345"  # gitleaks:allow
        dicom_bytes = _dicom_bytes(sop_instance_uid)

        (
            pact
            .upon_receiving(SUCCESS_DESCRIPTION)
            .given("a gateway action exists for the source message id")
            .with_request(
                method="PUT",
                path=f"/api/v1/dicom/{action_id}",
            )
            .with_header("Authorization", f"Bearer {local_dev_auth}")
            .with_header(
                "Content-Type",
                match.regex(
                    f"multipart/form-data; boundary={BOUNDARY}",
                    regex=r"multipart/form-data;\s*boundary=.+",
                ),
            )
            .with_binary_body(
                _multipart_dicom_body(sop_instance_uid, dicom_bytes),
                f"multipart/form-data; boundary={BOUNDARY}",
            )
            .will_respond_with(201)
            .with_header("Content-Type", "application/json")
            .with_body(_success_response_body(sop_instance_uid))
        )

        with pact.serve() as srv:
            uploader = DICOMUploader(api_endpoint=f"{srv.url}/api/v1/dicom")
            result = uploader.upload_dicom(
                sop_instance_uid=sop_instance_uid,
                dicom_stream=io.BytesIO(dicom_bytes),
                source_attributes=(action_id, None),
            )

            assert result is True

    def test_upload_dicom_forbidden(self, pact: Pact, local_dev_auth):
        """Contract: DICOM upload is rejected when the gateway action is not valid."""
        action_id = "22222222-2222-4222-8222-222222222222"  # gitleaks:allow
        sop_instance_uid = "1.2.840.113619.2.410.99999"  # gitleaks:allow
        dicom_bytes = _dicom_bytes(sop_instance_uid)

        (
            pact
            .upon_receiving("a request to upload a DICOM image for an unknown action")
            .given("no valid gateway action exists for the source message id")
            .with_request(
                method="PUT",
                path=f"/api/v1/dicom/{action_id}",
            )
            .with_header("Authorization", f"Bearer {local_dev_auth}")
            .with_header(
                "Content-Type",
                match.regex(
                    f"multipart/form-data; boundary={BOUNDARY}",
                    regex=r"multipart/form-data;\s*boundary=.+",
                ),
            )
            .with_binary_body(
                _multipart_dicom_body(sop_instance_uid, dicom_bytes),
                f"multipart/form-data; boundary={BOUNDARY}",
            )
            .will_respond_with(403)
            .with_header("Content-Type", "application/json")
            .with_body(
                _error_response_body(
                    status=403,
                    title="Forbidden",
                    detail="Authorisation failed: No valid GatewayAction found for the provided source_message_id and OID.",
                )
            )
        )

        with pact.serve() as srv:
            uploader = DICOMUploader(api_endpoint=f"{srv.url}/api/v1/dicom")
            result = uploader.upload_dicom(
                sop_instance_uid=sop_instance_uid,
                dicom_stream=io.BytesIO(dicom_bytes),
                source_attributes=(action_id, None),
            )

            assert result is False
