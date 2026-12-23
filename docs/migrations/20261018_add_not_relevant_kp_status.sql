-- Add 'not_relevant' to the kp_compile_session_entry status check constraint.
-- Used by the vector pre-filter to mark pages skipped before the LLM merge loop.
BEGIN;

ALTER TABLE kp_compile_session_entry
    DROP CONSTRAINT kp_compile_session_entry_status_check;

ALTER TABLE kp_compile_session_entry
    ADD CONSTRAINT kp_compile_session_entry_status_check
        CHECK (status IN ('pending', 'running', 'compiled', 'discarded', 'skipped', 'failed', 'not_relevant'));

COMMIT;
