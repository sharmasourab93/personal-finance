-- Reviewed: procedural code
--
-- Record a change of any field of a rule, such as its limits or its priority.
-- The reasons hold the whole rule before and after the change.
CREATE OR REPLACE FUNCTION ledger.record_rule_change() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    before jsonb = to_jsonb(OLD) - ARRAY['rule_id', 'created_at', 'updated_at'];
    after jsonb = to_jsonb(NEW) - ARRAY['rule_id', 'created_at', 'updated_at'];
BEGIN
    NEW.updated_at = CURRENT_TIMESTAMP;
    IF before <> after THEN
        INSERT INTO ledger.decisions (
            rule_id, old_category_id, new_category_id, old_status, new_status,
            old_reason, new_reason
        ) VALUES (
            OLD.rule_id, OLD.category_id, NEW.category_id, OLD.state,
            NEW.state, before::text, after::text
        );
    END IF;
    RETURN NEW;
END;
$$;
