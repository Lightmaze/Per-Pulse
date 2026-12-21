-- The ordinary consultation only needs a bounded window for one owner and
-- expert. Separate collaborator-wide and Work-local rows so irrelevant Works
-- never have to be scanned to establish that there are no applicable notes.
-- These are derived indexes on the original journal, not another data store.
CREATE INDEX IF NOT EXISTS idx_collaborator_feedback_global
    ON component_state (
        CASE WHEN json_valid(state) THEN json_extract(state,'$.source.owner_id') END,
        CASE WHEN json_valid(state) THEN json_extract(state,'$.source.expert_id') END,
        updated_at DESC, component
    ) WHERE component GLOB 'collaborator-feedback-v1:*'
        AND CASE WHEN json_valid(state) THEN json_extract(state,'$.current.withdrawn') END=0
        AND CASE WHEN json_valid(state) THEN json_extract(state,'$.current.scope') END='collaborator';

CREATE INDEX IF NOT EXISTS idx_collaborator_feedback_work
    ON component_state (
        CASE WHEN json_valid(state) THEN json_extract(state,'$.source.owner_id') END,
        CASE WHEN json_valid(state) THEN json_extract(state,'$.source.expert_id') END,
        CASE WHEN json_valid(state) THEN json_extract(state,'$.source.work_id') END,
        updated_at DESC, component
    ) WHERE component GLOB 'collaborator-feedback-v1:*'
        AND CASE WHEN json_valid(state) THEN json_extract(state,'$.current.withdrawn') END=0
        AND CASE WHEN json_valid(state) THEN json_extract(state,'$.current.scope') END IS NOT 'collaborator';
