from unittest.mock import PropertyMock

import pytest
from pydicom import Dataset
from pydicom.uid import generate_uid

from config import SMOKE_TEST_AET
from services.dicom import PENDING, SUCCESS
from services.mwl.c_find import CFind
from services.storage import MWLStorage, WorklistItem


@pytest.mark.integration
class TestCFindReturnsWorklistItems:
    @pytest.fixture
    def storage(self, tmp_dir):
        return MWLStorage(f"{tmp_dir}/test.db")

    @pytest.fixture(autouse=True)
    def with_worklist_items(self, storage):
        storage.store_worklist_item(
            WorklistItem(
                accession_number="ACC123456",
                patient_id="999123456",
                patient_name="SMITH^JANE",
                patient_birth_date="19800101",
                patient_sex="F",
                scheduled_date="20240101",
                scheduled_time="090000",
                modality="MG",
                procedure_code="12345-6",
                study_description="MAMMOGRAPHY",
                study_instance_uid=generate_uid(),
                source_message_id="MSGID123456",
            )
        )
        storage.store_worklist_item(
            WorklistItem(
                accession_number="ACC234567",
                patient_id="999234567",
                patient_name="JONES^MARY",
                patient_birth_date="19900202",
                patient_sex="F",
                scheduled_date="20240302",
                scheduled_time="094500",
                modality="MG",
                procedure_code="12345-6",
                study_description="MAMMOGRAPHY",
                study_instance_uid=generate_uid(),
                source_message_id="MSGID123456",
            )
        )

        yield storage

    @pytest.fixture
    def event(self):
        dataset = Dataset()
        sps = Dataset()
        dataset.ScheduledProcedureStepSequence = [sps]
        event = PropertyMock()
        event.assoc.requestor.ae_title = "ae-title"
        event.identifier = dataset
        return event

    def test_cfind_returns_scheduled_items(self, event, storage):
        """C-FIND returns scheduled items."""
        results = list(CFind(storage).call(event))
        assert len(results) == 3

        status, ds = results[0]
        assert status == PENDING
        assert ds.PatientID == "999123456"
        assert ds.PatientName == "SMITH^JANE"
        assert ds.PatientBirthDate == "19800101"
        assert ds.PatientSex == "F"
        assert ds.AccessionNumber == "ACC123456"
        assert ds.StudyDescription == "MAMMOGRAPHY"
        assert ds.ScheduledProcedureStepSequence[0].Modality == "MG"
        assert ds.ScheduledProcedureStepSequence[0].ScheduledProcedureStepDescription == "MAMMOGRAPHY"
        assert ds.ScheduledProcedureStepSequence[0].ScheduledProcedureStepStartDate == "20240101"
        assert ds.ScheduledProcedureStepSequence[0].ScheduledProcedureStepStartTime == "090000"

        status, ds = results[1]
        assert status == PENDING
        assert ds.PatientID == "999234567"
        assert ds.PatientName == "JONES^MARY"
        assert ds.PatientBirthDate == "19900202"
        assert ds.PatientSex == "F"
        assert ds.AccessionNumber == "ACC234567"
        assert ds.StudyDescription == "MAMMOGRAPHY"
        assert ds.ScheduledProcedureStepSequence[0].Modality == "MG"
        assert ds.ScheduledProcedureStepSequence[0].ScheduledProcedureStepDescription == "MAMMOGRAPHY"
        assert ds.ScheduledProcedureStepSequence[0].ScheduledProcedureStepStartDate == "20240302"
        assert ds.ScheduledProcedureStepSequence[0].ScheduledProcedureStepStartTime == "094500"

        status, ds = results[2]
        assert status == SUCCESS
        assert ds is None

    def test_cfind_filters_by_scheduled_date_range(self, event, storage):
        """C-FIND filters by scheduled date range."""
        event.identifier.ScheduledProcedureStepSequence[0].ScheduledProcedureStepStartDate = "20240101-20240201"

        results = list(CFind(storage).call(event))

        assert len(results) == 2

        status, ds = results[0]
        assert status == PENDING
        assert ds.PatientID == "999123456"
        assert ds.PatientName == "SMITH^JANE"
        assert ds.PatientBirthDate == "19800101"
        assert ds.AccessionNumber == "ACC123456"
        assert ds.ScheduledProcedureStepSequence[0].Modality == "MG"
        assert ds.ScheduledProcedureStepSequence[0].ScheduledProcedureStepStartDate == "20240101"

        status, ds = results[1]
        assert status == SUCCESS
        assert ds is None

    def test_cfind_filters_by_accession_number(self, event, storage):
        """C-FIND filters by accession number."""
        event.identifier.AccessionNumber = "ACC234567"
        results = list(CFind(storage).call(event))
        assert len(results) == 2
        status, ds = results[0]
        assert status == PENDING
        assert ds.PatientID == "999234567"
        assert ds.PatientName == "JONES^MARY"
        assert ds.PatientBirthDate == "19900202"
        assert ds.AccessionNumber == "ACC234567"

    def test_cfind_filters_by_before_scheduled_date(self, event, storage):
        """C-FIND filters by before scheduled date."""
        event.identifier.ScheduledProcedureStepSequence[0].ScheduledProcedureStepStartDate = "-20240101"

        results = list(CFind(storage).call(event))

        assert len(results) == 2

        status, ds = results[0]
        assert status == PENDING
        assert ds.PatientID == "999123456"
        assert ds.PatientName == "SMITH^JANE"
        assert ds.PatientBirthDate == "19800101"
        assert ds.AccessionNumber == "ACC123456"
        assert ds.ScheduledProcedureStepSequence[0].Modality == "MG"
        assert ds.ScheduledProcedureStepSequence[0].ScheduledProcedureStepStartDate == "20240101"

        status, ds = results[1]
        assert status == SUCCESS
        assert ds is None

    def test_cfind_filters_by_after_scheduled_date(self, event, storage):
        """C-FIND filters by after scheduled date."""
        event.identifier.ScheduledProcedureStepSequence[0].ScheduledProcedureStepStartDate = "20240201-"
        results = list(CFind(storage).call(event))

        assert len(results) == 2

        status, ds = results[0]
        assert status == PENDING
        assert ds.PatientID == "999234567"
        assert ds.PatientName == "JONES^MARY"
        assert ds.PatientBirthDate == "19900202"
        assert ds.AccessionNumber == "ACC234567"
        assert ds.ScheduledProcedureStepSequence[0].Modality == "MG"
        assert ds.ScheduledProcedureStepSequence[0].ScheduledProcedureStepStartDate == "20240302"

        status, ds = results[1]
        assert status == SUCCESS
        assert ds is None

    def test_cfind_filters_by_scheduled_time_range(self, event, storage):
        """C-FIND filters by scheduled time range."""
        event.identifier.ScheduledProcedureStepSequence[0].ScheduledProcedureStepStartTime = "090000-093000"

        results = list(CFind(storage).call(event))

        assert len(results) == 2

        status, ds = results[0]
        assert status == PENDING
        assert ds.PatientID == "999123456"
        assert ds.PatientName == "SMITH^JANE"
        assert ds.PatientBirthDate == "19800101"
        assert ds.AccessionNumber == "ACC123456"
        assert ds.ScheduledProcedureStepSequence[0].Modality == "MG"
        assert ds.ScheduledProcedureStepSequence[0].ScheduledProcedureStepStartTime == "090000"

        status, ds = results[1]
        assert status == SUCCESS
        assert ds is None

    def test_cfind_filters_by_before_scheduled_time(self, event, storage):
        """C-FIND filters by before scheduled time."""
        event.identifier.ScheduledProcedureStepSequence[0].ScheduledProcedureStepStartTime = "-093000"

        results = list(CFind(storage).call(event))

        assert len(results) == 2

        status, ds = results[0]
        assert status == PENDING
        assert ds.PatientID == "999123456"
        assert ds.PatientName == "SMITH^JANE"
        assert ds.PatientBirthDate == "19800101"
        assert ds.AccessionNumber == "ACC123456"
        assert ds.ScheduledProcedureStepSequence[0].Modality == "MG"
        assert ds.ScheduledProcedureStepSequence[0].ScheduledProcedureStepStartTime == "090000"

        status, ds = results[1]
        assert status == SUCCESS
        assert ds is None

    def test_cfind_filters_by_after_scheduled_time(self, event, storage):
        """C-FIND filters by after scheduled time."""
        event.identifier.ScheduledProcedureStepSequence[0].ScheduledProcedureStepStartTime = "093000-"

        results = list(CFind(storage).call(event))

        assert len(results) == 2

        status, ds = results[0]
        assert status == PENDING
        assert ds.PatientID == "999234567"
        assert ds.PatientName == "JONES^MARY"
        assert ds.PatientBirthDate == "19900202"
        assert ds.AccessionNumber == "ACC234567"
        assert ds.ScheduledProcedureStepSequence[0].Modality == "MG"
        assert ds.ScheduledProcedureStepSequence[0].ScheduledProcedureStepStartTime == "094500"

        status, ds = results[1]
        assert status == SUCCESS
        assert ds is None

    def test_cfind_filters_by_date_and_time_range(self, event, storage):
        """C-FIND filters by date and time range."""
        event.identifier.ScheduledProcedureStepSequence[0].ScheduledProcedureStepStartDate = "20240101-20240201"
        event.identifier.ScheduledProcedureStepSequence[0].ScheduledProcedureStepStartTime = "090000-093000"

        results = list(CFind(storage).call(event))

        assert len(results) == 2

        status, ds = results[0]
        assert status == PENDING
        assert ds.PatientID == "999123456"
        assert ds.PatientName == "SMITH^JANE"
        assert ds.PatientBirthDate == "19800101"
        assert ds.AccessionNumber == "ACC123456"
        assert ds.ScheduledProcedureStepSequence[0].Modality == "MG"
        assert ds.ScheduledProcedureStepSequence[0].ScheduledProcedureStepStartDate == "20240101"
        assert ds.ScheduledProcedureStepSequence[0].ScheduledProcedureStepStartTime == "090000"

        status, ds = results[1]
        assert status == SUCCESS
        assert ds is None

    def test_cfind_filters_by_modality(self, event, storage):
        """C-FIND filters by modality."""
        storage.store_worklist_item(
            WorklistItem(
                accession_number="ACC999999",
                patient_id="999234567",
                patient_name="JONES^MARY",
                patient_birth_date="19900202",
                patient_sex="F",
                scheduled_date="20240101",
                scheduled_time="094500",
                modality="CT",
                procedure_code="12345-6",
                study_description="MAMMOGRAPHY",
                study_instance_uid=generate_uid(),
                source_message_id="MSGID123456",
            )
        )
        event.identifier.ScheduledProcedureStepSequence[0].Modality = "MG"

        results = list(CFind(storage).call(event))

        assert len(results) == 3

        status, ds = results[0]
        assert status == PENDING
        assert ds.PatientID == "999123456"
        assert ds.PatientName == "SMITH^JANE"
        status, ds = results[1]
        assert status == PENDING
        assert ds.PatientID == "999234567"
        assert ds.PatientName == "JONES^MARY"
        status, ds = results[2]
        assert status == SUCCESS
        assert ds is None

    def test_cfind_filters_by_patient_id(self, event, storage):
        """C-FIND filters by patient id."""
        event.identifier.PatientID = "999234567"

        results = list(CFind(storage).call(event))

        assert len(results) == 2

        status, ds = results[0]
        assert status == PENDING
        assert ds.PatientID == "999234567"
        assert ds.PatientName == "JONES^MARY"
        assert ds.AccessionNumber == "ACC234567"

        status, ds = results[1]
        assert status == SUCCESS
        assert ds is None

    def test_cfind_hides_internal_test_items_from_regular_modalities(self, event, storage):
        """Internally emulated test items are only returned to internal test clients."""
        storage.store_worklist_item(
            WorklistItem(
                accession_number="SMOKE-123456",
                patient_id="999999999",
                patient_name="TEST^PATIENT",
                patient_birth_date="19900101",
                patient_sex="F",
                scheduled_date="20240101",
                scheduled_time="094500",
                modality="MG",
                procedure_code="12345-6",
                study_description="MAMMOGRAPHY",
                study_instance_uid=generate_uid(),
                source_message_id="SMOKE-123456",
                is_internal_test_item=True,
            )
        )

        regular_results = list(CFind(storage).call(event))
        regular_accessions = [ds.AccessionNumber for status, ds in regular_results if status == PENDING]
        assert regular_accessions == ["ACC123456", "ACC234567"]

        event.assoc.requestor.ae_title = SMOKE_TEST_AET
        test_client_results = list(CFind(storage).call(event))
        test_client_accessions = [ds.AccessionNumber for status, ds in test_client_results if status == PENDING]
        assert test_client_accessions == ["ACC123456", "SMOKE-123456", "ACC234567"]
