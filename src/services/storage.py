import glob
import hashlib
import logging
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, List, Optional

from filelock import FileLock

from models import WorklistItem
from services.mwl import MWLStatusManager

logger = logging.getLogger(__name__)


class InstanceExistsError(Exception):
    pass


class Storage:
    _thread_lock = threading.Lock()

    def __init__(self, db_path: str):
        """
        Initialize storage with database.
        Args:
            db_path: Path to SQLite database
        """
        self.db_path = db_path
        self._lock_path = Path(db_path).with_suffix(".lock")
        self._migrate_db()

        # Enable WAL mode for better concurrent access
        with self._get_connection() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.commit()

    @contextmanager
    def _get_connection(self):
        """Get a database connection with proper error handling."""
        conn = None
        try:
            conn = sqlite3.connect(self.db_path, timeout=30.0)
            conn.row_factory = sqlite3.Row
            yield conn
        finally:
            if conn:
                conn.close()

    @contextmanager
    def _migration_lock(self):
        """Acquire a file lock for database migrations."""
        lock = FileLock(str(self._lock_path))
        with lock:
            with self.__class__._thread_lock:
                yield

    def _migrate_db(self):
        """Migrate the database schema if needed."""
        db_dir = os.path.dirname(self.db_path)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)

        with self._migration_lock():
            if not self.sorted_migration_files:
                logger.info("No migration files found.")
                return

            with self._get_connection() as conn:
                cursor = conn.execute("PRAGMA user_version")
                current_version = cursor.fetchone()[0]
                for migration_file in self.sorted_migration_files:
                    version = int(migration_file.stem.split("_")[0])
                    if version > current_version:
                        logger.info(f"Applying migration {migration_file.name}")
                        conn.executescript("BEGIN IMMEDIATE;\n" + migration_file.read_text())
                        conn.execute(f"PRAGMA user_version={version}")
                        conn.commit()

    @property
    def sorted_migration_files(self) -> List[Path]:
        """Return a list of migration files sorted by version number."""
        migration_files = glob.glob(f"{self.migrations_path}/*.sql")
        return sorted((Path(f) for f in migration_files), key=lambda path: int(path.stem.split("_")[0]))

    @property
    def migrations_path(self) -> str:
        """Return the path to the migrations directory. Overridden by subclasses."""
        return os.path.join(Path(__file__).parent.parent, "database")


class PACSStorage(Storage):
    """
    PACS Storage Service.

    Manages DICOM image storage using hash-based directory structure and SQLite database.
    """

    def __init__(self, db_path: str = "/var/lib/pacs/pacs.db", storage_root: str = "/var/lib/pacs/storage"):
        """
        Initialize PACS storage.

        Args:
            db_path: Path to SQLite database
            storage_root: Root directory for DICOM file storage
        """
        super().__init__(db_path)
        self.storage_root = Path(storage_root)
        self.storage_root.mkdir(parents=True, exist_ok=True)

        logger.info(f"PACS storage initialized: db={db_path}, storage={storage_root}")

    @property
    def migrations_path(self) -> str:
        """Return the path to the migrations directory for the PACS database."""
        return os.path.join(super().migrations_path, "pacs")

    def _compute_storage_path(self, sop_instance_uid: str) -> str:
        """
        Compute hash-based storage path for a SOP Instance UID.

        Uses first 2 chars of hash as first level, next 2 as second level.
        Example: "1.2.3.4.5" -> hash -> "a1/b2/a1b2c3d4e5f6.dcm"  # gitleaks:allow

        Args:
            sop_instance_uid: SOP Instance UID

        Returns:
            Relative path for storage
        """
        # Hash the UID to get consistent path
        hex = hashlib.sha256(sop_instance_uid.encode()).hexdigest()

        return f"{hex[:2]}/{hex[2:4]}/{hex[:16]}.dcm"

    def store_instance(
        self, sop_instance_uid: str, file_data: bytes, metadata: Dict, source_aet: str = "UNKNOWN"
    ) -> str:
        """
        Store a DICOM instance.

        Args:
            sop_instance_uid: SOP Instance UID
            file_data: Raw DICOM file bytes
            metadata: Dictionary of DICOM metadata
            source_aet: AE Title of sender

        Returns:
            Absolute path where file was stored

        Raises:
            InstanceExistsError: If instance already exists
        """
        if self.instance_exists(sop_instance_uid):
            raise InstanceExistsError(f"Instance already exists: {sop_instance_uid}")

        rel_path, abs_path, file_size, storage_hash = self.store_file(sop_instance_uid, file_data)

        # Store metadata in database
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO stored_instances (
                    sop_instance_uid, storage_path, file_size, storage_hash,
                    patient_id, patient_name, accession_number, source_aet,
                    source_message_id, source_system_url,
                    status
                ) VALUES (
                    ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?,
                    'STORED'
                )
            """,
                (
                    sop_instance_uid,
                    str(rel_path),
                    file_size,
                    storage_hash,
                    metadata.get("patient_id"),
                    metadata.get("patient_name"),
                    metadata.get("accession_number"),
                    source_aet,
                    metadata.get("source_message_id"),
                    metadata.get("source_system_url"),
                ),
            )
            conn.commit()

        logger.info(f"Stored instance: {sop_instance_uid} -> {rel_path} ({file_size} bytes)")

        return str(abs_path)

    def instance_exists(self, sop_instance_uid: str) -> bool:
        """Check if instance exists in database."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT 1 FROM stored_instances WHERE sop_instance_uid = ? AND status = 'STORED'", (sop_instance_uid,)
            )
            return cursor.fetchone() is not None

    def store_file(self, sop_instance_uid: str, file_data: bytes) -> tuple[str, Path, int, str]:
        """
        Store file data on disk in hash-based directory structure.
        """
        rel_path = self._compute_storage_path(sop_instance_uid)
        abs_path = self.storage_root / rel_path

        abs_path.parent.mkdir(parents=True, exist_ok=True)

        abs_path.write_bytes(file_data)
        file_size = len(file_data)

        storage_hash = hashlib.sha256(file_data).hexdigest()

        return (rel_path, abs_path, file_size, storage_hash)

    def close(self):
        """Close storage (cleanup if needed)."""
        logger.info("PACS storage closed")

    def get_instance(self, sop_instance_uid: str) -> Optional[Dict]:
        """Get a stored instance by SOP Instance UID."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT sop_instance_uid, storage_path, accession_number, patient_id,
                       patient_name, file_size, status, upload_status, upload_error,
                       upload_attempt_count, created_at
                FROM stored_instances
                WHERE sop_instance_uid = ?
                """,
                (sop_instance_uid,),
            )
            row = cursor.fetchone()
            return dict(row) if row else None

    def get_instance_by_accession(self, accession_number: str) -> Optional[Dict]:
        """Get a stored instance by accession number."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT sop_instance_uid, storage_path, accession_number, patient_id,
                       patient_name, file_size, status, upload_status, upload_error,
                       upload_attempt_count, created_at
                FROM stored_instances
                WHERE accession_number = ?
                """,
                (accession_number,),
            )
            row = cursor.fetchone()
            return dict(row) if row else None

    def get_pending_uploads(self, limit: int = 10, max_retries: int = 3) -> List[Dict]:
        """Get stored instances pending upload"""
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT sop_instance_uid, storage_path, accession_number,
                       file_size, upload_attempt_count,
                       source_message_id, source_system_url
                FROM stored_instances
                WHERE upload_status = 'PENDING'
                  AND status = 'STORED'
                  AND upload_attempt_count < ?
                ORDER BY created_at ASC
                LIMIT ?
                """,
                (max_retries, limit),
            )
            return [dict(row) for row in cursor.fetchall()]

    def mark_upload_started(self, sop_instance_uid: str) -> None:
        """Mark an instance as upload in progress"""
        with self._get_connection() as conn:
            conn.execute(
                """
                UPDATE stored_instances
                SET upload_status = 'UPLOADING',
                    last_upload_attempt = CURRENT_TIMESTAMP,
                    upload_attempt_count = upload_attempt_count + 1
                WHERE sop_instance_uid = ?
                """,
                (sop_instance_uid,),
            )
            conn.commit()

    def mark_upload_complete(self, sop_instance_uid: str) -> None:
        """Mark an instance upload as complete"""
        with self._get_connection() as conn:
            conn.execute(
                """
                UPDATE stored_instances
                SET upload_status = 'COMPLETE',
                    uploaded_at = CURRENT_TIMESTAMP,
                    upload_error = NULL
                WHERE sop_instance_uid = ?
                """,
                (sop_instance_uid,),
            )
            conn.commit()

    def mark_upload_failed(self, sop_instance_uid: str, error: str, permanent: bool = False) -> None:
        """Mark an instance upload as failed"""
        status = "FAILED" if permanent else "PENDING"
        with self._get_connection() as conn:
            conn.execute(
                """
                UPDATE stored_instances
                SET upload_status = ?,
                    upload_error = ?
                WHERE sop_instance_uid = ?
                """,
                (status, error[:500], sop_instance_uid),
            )
            conn.commit()

    def delete_instance(self, sop_instance_uid) -> bool:
        """Delete a stored instance from database and disk."""
        instance = self.get_instance(sop_instance_uid)
        if not instance:
            return False
        # Delete file from disk
        storage_path = self.storage_root / instance["storage_path"]
        if storage_path.exists():
            storage_path.unlink()
        # Delete from database
        with self._get_connection() as conn:
            conn.execute("DELETE FROM stored_instances WHERE sop_instance_uid = ?", (sop_instance_uid,))
            conn.commit()
        logger.info("Deleted instance: %s", sop_instance_uid)
        return True


class WorklistItemNotFoundError(Exception):
    """Raised when a worklist item is not found in storage."""

    pass


class WorklistItemExistsError(Exception):
    """Raised when a worklist item with the same accession number already exists."""

    pass


class MWLStorage(Storage):
    def __init__(self, db_path: str = "/var/lib/pacs/worklist.db"):
        """
        Initialize Worklist storage.

        Args:
            db_path: Path to SQLite database
        """
        super().__init__(db_path)
        logger.info(f"Worklist storage initialized: db={db_path}")

    @property
    def migrations_path(self) -> str:
        """Return the path to the migrations directory for worklist db."""
        return os.path.join(super().migrations_path, "worklist")

    def store_worklist_item(
        self,
        worklist_item: WorklistItem,
    ) -> str:
        """
        Add a new worklist item.

        Args:
            item: WorklistItem dataclass instance

        Returns:
            The accession number of the created item

        Raises:
            sqlite3.IntegrityError: If accession number already exists
        """
        try:
            with self._get_connection() as conn:
                conn.execute(
                    (
                        "INSERT INTO worklist_items (accession_number, modality, patient_birth_date, "
                        "patient_id, patient_name, patient_sex, procedure_code, scheduled_date, "
                        "scheduled_time, source_message_id, source_system_url, study_description, "
                        "study_instance_uid, is_internal_test_item"
                        ") VALUES (:accession_number, :modality, :patient_birth_date, "
                        ":patient_id, :patient_name, :patient_sex, :procedure_code, "
                        ":scheduled_date, :scheduled_time, :source_message_id, :source_system_url, "
                        ":study_description, :study_instance_uid, :is_internal_test_item)"
                    ),
                    worklist_item.__dict__,
                )
                conn.commit()
        except sqlite3.IntegrityError:
            raise WorklistItemExistsError(f"Worklist item already exists: {worklist_item.accession_number}")

        return worklist_item.accession_number

    def find_worklist_items(
        self,
        accession_number: Optional[str] = None,
        modality: Optional[str] = None,
        scheduled_date: Optional[str] = None,
        scheduled_time: Optional[str] = None,
        patient_id: Optional[str] = None,
        patient_name: Optional[str] = None,
        include_internal_test_items: bool = False,
    ) -> List[WorklistItem]:
        """
        Query worklist items with optional filters.

        Args:
            accession_number: Filter by accession number
            modality: Filter by modality (e.g., "MG")
            scheduled_date: Filter by scheduled date (YYYYMMDD, or range like "20240101-20240131")
            scheduled_time: Filter by scheduled time (HHMMSS, or range like "080000-170000")
            patient_id: Filter by patient ID
            patient_name: Filter by patient name
            include_internal_test_items: Include internally emulated test items (hidden by default)

        Returns:
            List of WorklistItem instances matching the criteria
        """
        query = (
            "SELECT accession_number, modality, patient_birth_date, patient_id, "
            "patient_name, patient_sex, procedure_code, scheduled_date, scheduled_time, "
            "source_message_id, source_system_url, study_description, "
            "study_instance_uid, status, mpps_instance_uid, is_internal_test_item "
            "FROM worklist_items"
        )
        where_clauses = ["status NOT IN ('COMPLETED', 'DISCONTINUED')"]
        params = []

        if not include_internal_test_items:
            where_clauses.append("is_internal_test_item = 0")

        if accession_number:
            where_clauses.append("accession_number = ?")
            params.append(accession_number)

        if modality:
            where_clauses.append("modality = ?")
            params.append(modality)

        if scheduled_date:
            where_clause, clause_params = self.scheduled_query_clause("scheduled_date", scheduled_date)
            where_clauses.append(where_clause)
            params.extend(clause_params)

        if scheduled_time:
            where_clause, clause_params = self.scheduled_query_clause("scheduled_time", scheduled_time)
            where_clauses.append(where_clause)
            params.extend(clause_params)

        if patient_id:
            where_clauses.append("patient_id = ?")
            params.append(patient_id)

        if patient_name:
            # Convert DICOM wildcards (* → %, ? → _) to SQL LIKE syntax.
            sql_pattern = patient_name.replace("*", "%").replace("?", "_")
            if sql_pattern == patient_name:  # no wildcards were present
                where_clauses.append("UPPER(patient_name) = UPPER(?)")
            else:
                where_clauses.append("UPPER(patient_name) LIKE UPPER(?)")
            params.append(sql_pattern)

        if where_clauses:
            query += " WHERE " + " AND ".join(where_clauses)

        query += " ORDER BY scheduled_date, scheduled_time"

        with self._get_connection() as conn:
            cursor = conn.execute(query, params)

            return [WorklistItem(**row) for row in cursor.fetchall()]

    def scheduled_query_clause(self, param_name: str, param_value: str) -> tuple[str, List[str]]:
        """
        Helper to build SQL clause for scheduled date/time parameters.

        Args:
            param_name: "scheduled_date" or "scheduled_time"
            param_value: Value to filter by (e.g., "20240101", "20240101-20240131", "-20240131", "20240101-")

        Returns:
            Tuple of (SQL clause string, list of parameters)
        """
        if param_value.endswith("-"):
            return f"{param_name} >= ?", [param_value[:-1].strip()]
        elif param_value.startswith("-"):
            return f"{param_name} <= ?", [param_value[1:].strip()]
        elif "-" in param_value:
            start, end = [s.strip() for s in param_value.split("-", 1)]
            return f"{param_name} >= ? AND {param_name} <= ?", [start, end]
        else:
            return f"{param_name} = ?", [param_value.strip()]

    def get_worklist_item(self, accession_number: str) -> Optional[WorklistItem]:
        """
        Get a single WorklistItem instance by accession number.

        Args:
            accession_number: The accession number to look up

        Returns:
            WorklistItem instance, or None if not found
        """
        with self._get_connection() as conn:
            cursor = conn.execute(
                (
                    "SELECT accession_number, modality, patient_birth_date, patient_id, "
                    "patient_name, patient_sex, procedure_code, scheduled_date, scheduled_time, "
                    "source_message_id, source_system_url, study_description, "
                    "study_instance_uid, status, mpps_instance_uid, is_internal_test_item "
                    "FROM worklist_items WHERE accession_number = ?"
                ),
                (accession_number,),
            )
            row = cursor.fetchone()

        return WorklistItem(**row) if row else None

    def update_status(
        self, accession_number: str, status: str, mpps_instance_uid: Optional[str] = None
    ) -> Optional[str]:
        """
        Transition a worklist item to a new status, enforcing valid state transitions.

        Args:
            accession_number: The accession number of the worklist item to update
            status: Target status
            mpps_instance_uid: Optional MPPS instance UID

        Returns:
            source_message_id if item was updated, None if not found
        """
        from_statuses, to_status = MWLStatusManager.transition_for(status)
        placeholders = ", ".join("?" for _ in from_statuses)

        with self._get_connection() as conn:
            cursor = conn.execute(
                f"""
                UPDATE worklist_items
                SET status = ?,
                    mpps_instance_uid = COALESCE(?, mpps_instance_uid),
                    updated_at = CURRENT_TIMESTAMP
                WHERE accession_number = ?
                AND status IN ({placeholders})
                """,
                (to_status, mpps_instance_uid, accession_number, *from_statuses),
            )
            conn.commit()

            if cursor.rowcount == 0:
                return None

            result = conn.execute(
                "SELECT source_message_id FROM worklist_items WHERE accession_number = ?",
                (accession_number,),
            ).fetchone()
            return result["source_message_id"] if result is not None else None

    def update_study_instance_uid(self, accession_number: str, study_instance_uid: str) -> bool:
        """
        Update the study instance UID for a worklist item.

        Args:
            accession_number: The accession number to update
            study_instance_uid: The Study Instance UID

        Returns:
            True if item was updated, False if not found
        """
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                UPDATE worklist_items
                SET study_instance_uid = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE accession_number = ?
            """,
                (study_instance_uid, accession_number),
            )
            conn.commit()

            if cursor.rowcount == 0:
                raise WorklistItemNotFoundError(f"Worklist item not found: {accession_number}")

            return True

    def delete_worklist_item(self, accession_number: str) -> bool:
        """
        Delete a worklist item.

        Args:
            accession_number: The accession number to delete

        Returns:
            True if item was deleted, raises WorklistItemNotFoundError if not found
        """
        with self._get_connection() as conn:
            cursor = conn.execute("DELETE FROM worklist_items WHERE accession_number = ?", (accession_number,))
            conn.commit()

            if cursor.rowcount == 0:
                raise WorklistItemNotFoundError(f"Worklist item not found: {accession_number}")

            return True

    def get_source_attributes(self, accession_number: str) -> tuple[Optional[str], Optional[str]]:
        """
        Get the source_message_id and source_system_url for a worklist item by accession number.
        """
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT source_message_id, source_system_url FROM worklist_items WHERE accession_number = ?",
                (accession_number,),
            )
            row = cursor.fetchone()
            return (row["source_message_id"], row["source_system_url"]) if row else (None, None)

    def get_source_message_id(self, accession_number: str) -> Optional[str]:
        """
        Get the source_message_id for a worklist item by accession number.
        """
        source_attributes = self.get_source_attributes(accession_number)
        if source_attributes and len(source_attributes):
            return source_attributes[0]
        else:
            return None

    def mpps_instance_exists(self, mpps_instance_uid: str) -> bool:
        """Check if an MPPS instance UID already exists in any worklist item."""
        with self._get_connection() as conn:
            cursor = conn.execute("SELECT 1 FROM worklist_items WHERE mpps_instance_uid = ?", (mpps_instance_uid,))
            return cursor.fetchone() is not None

    def get_worklist_item_by_mpps_instance_uid(self, mpps_instance_uid: str | None) -> Optional[WorklistItem]:
        """Get a worklist item by its associated MPPS instance UID."""
        if mpps_instance_uid is None:
            return None

        with self._get_connection() as conn:
            cursor = conn.execute(
                (
                    "SELECT accession_number, modality, patient_birth_date, patient_id, "
                    "patient_name, patient_sex, procedure_code, scheduled_date, scheduled_time, "
                    "source_message_id, study_description, study_instance_uid, status, mpps_instance_uid, "
                    "is_internal_test_item FROM worklist_items WHERE mpps_instance_uid = ?"
                ),
                (mpps_instance_uid,),
            )
            row = cursor.fetchone()
            return WorklistItem(**row) if row else None
