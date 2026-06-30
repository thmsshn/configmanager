ALTER TABLE reconfiguration_task_status
  ADD COLUMN IF NOT EXISTS record_type TEXT NOT NULL DEFAULT 'TASK'; -- 'TASK' | 'SYNC'

ALTER TABLE reconfiguration_task_status
  ALTER COLUMN task_id DROP NOT NULL;
