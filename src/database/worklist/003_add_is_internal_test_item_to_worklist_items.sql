-- Internally emulated test/smoke worklist items are flagged so they can be
-- kept out of the worklist returned to regular modalities. Items intended for
-- a real modality (emulate_modality=false) are not flagged. Existing smoke
-- items are flagged too, so work left behind by a failed run is not exposed.
ALTER TABLE worklist_items
ADD COLUMN is_internal_test_item INTEGER NOT NULL DEFAULT 0;

UPDATE worklist_items
SET is_internal_test_item = 1
WHERE source_message_id LIKE 'SMOKE-%' OR accession_number LIKE 'SMOKE-%';
