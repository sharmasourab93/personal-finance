-- Reviewed: procedural code
--
-- A cash or deposit row must agree with the bank row or alert behind it.
CREATE FUNCTION ledger.check_bank_row() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    bank record;
BEGIN
    -- The statement is final, so an alert counts only without one.
    IF NEW.source_record_id IS NOT NULL THEN
        SELECT institution_code, direction, amount INTO bank
        FROM source.source_tracker
        WHERE source_record_id = NEW.source_record_id;
    ELSIF NEW.notification_id IS NOT NULL THEN
        SELECT institution_code, direction, amount INTO bank
        FROM source.transaction_notifications
        WHERE notification_id = NEW.notification_id;
    ELSE
        RETURN NEW;
    END IF;
    -- A missing row is left to the foreign key.
    IF FOUND AND (
        bank.amount <> NEW.amount
        OR bank.direction <> CASE WHEN NEW.kind IN ('withdrawal', 'placed')
                                  THEN 'debit' ELSE 'credit' END
        -- Only deposits name the bank.
        OR bank.institution_code <> coalesce(
            to_jsonb(NEW) ->> 'institution_code', bank.institution_code
        )
    ) THEN
        RAISE EXCEPTION 'This does not agree with the bank row'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER check_bank_row
BEFORE INSERT OR UPDATE ON ledger.cash_transactions
FOR EACH ROW EXECUTE FUNCTION ledger.check_bank_row();

CREATE TRIGGER check_bank_row
BEFORE INSERT OR UPDATE ON ledger.fixed_deposits
FOR EACH ROW EXECUTE FUNCTION ledger.check_bank_row();

-- The type of a category is fixed once anything uses it. Add a new category
-- and retire the old one instead.
CREATE FUNCTION ledger.check_category() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.type <> OLD.type AND (
        EXISTS (SELECT 1 FROM ledger.transactions
                WHERE category_id = OLD.category_id)
        OR EXISTS (SELECT 1 FROM ledger.category_rules
                   WHERE category_id = OLD.category_id)
        OR EXISTS (SELECT 1 FROM ledger.assets
                   WHERE category_id = OLD.category_id)
    ) THEN
        RAISE EXCEPTION 'This category is used, so its type cannot change'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER check_category
BEFORE UPDATE OF type ON ledger.categories
FOR EACH ROW EXECUTE FUNCTION ledger.check_category();
