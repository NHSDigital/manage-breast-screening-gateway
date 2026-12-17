-- Store action/source attributes on instances so upload can resolve the cloud
-- action even if the originating worklist item has been cleaned up.
ALTER TABLE stored_instances ADD COLUMN source_message_id TEXT;
ALTER TABLE stored_instances ADD COLUMN source_system_url TEXT;
