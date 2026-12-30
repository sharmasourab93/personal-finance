-- Reviewed: procedural code
--
-- An alert and its statement row can be saved apart when the match is unclear.
-- To join them later, one row replaces the other: set replaced_by on the row
-- that goes, then give its source to the row that stays. The replaced row is
-- kept with its history, and is never counted.
ALTER TABLE ledger.transactions
    ADD COLUMN replaced_by bigint
        REFERENCES ledger.transactions (transaction_id),
    ADD CONSTRAINT transactions_not_replaced_by_itself
        CHECK (replaced_by <> transaction_id);

-- Each source is used once for each part, apart from replaced rows.
ALTER TABLE ledger.transactions
    DROP CONSTRAINT transactions_source_record_id_part_no_key,
    DROP CONSTRAINT transactions_notification_id_part_no_key,
    DROP CONSTRAINT transactions_cash_id_part_no_key;
CREATE UNIQUE INDEX transactions_source_record_once
    ON ledger.transactions (source_record_id, part_no)
    WHERE replaced_by IS NULL;
CREATE UNIQUE INDEX transactions_notification_once
    ON ledger.transactions (notification_id, part_no)
    WHERE replaced_by IS NULL;
CREATE UNIQUE INDEX transactions_cash_once
    ON ledger.transactions (cash_id, part_no)
    WHERE replaced_by IS NULL;
CREATE INDEX transactions_replaced_by_idx
    ON ledger.transactions (replaced_by) WHERE replaced_by IS NOT NULL;

-- A replaced row has no confirmed links, and an amount is never lower than the
-- confirmed links that use it.
CREATE FUNCTION ledger.check_transaction() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    used numeric;
BEGIN
    SELECT greatest(
        coalesce(sum(amount) FILTER (
            WHERE transaction_id = NEW.transaction_id
        ), 0),
        coalesce(sum(amount) FILTER (
            WHERE other_transaction_id = NEW.transaction_id
        ), 0)
    ) INTO used
    FROM ledger.links
    WHERE status = 'confirmed'
      AND NEW.transaction_id IN (transaction_id, other_transaction_id);
    IF used > NEW.amount THEN
        RAISE EXCEPTION 'The confirmed links use more than this amount'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.replaced_by IS NOT NULL THEN
        IF used > 0 THEN
            RAISE EXCEPTION 'Move the confirmed links before replacing this'
                USING ERRCODE = 'check_violation';
        END IF;
        -- The lock keeps two rows from replacing each other.
        PERFORM 1 FROM ledger.transactions
        WHERE transaction_id = NEW.replaced_by AND replaced_by IS NULL
        FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'The other transaction is replaced itself'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER check_transaction
BEFORE UPDATE OF amount, replaced_by ON ledger.transactions
FOR EACH ROW EXECUTE FUNCTION ledger.check_transaction();

-- The same as in 0042, and a replaced transaction is refused.
CREATE OR REPLACE FUNCTION ledger.check_link() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    held numeric;
    used numeric;
BEGIN
    NEW.updated_at = CURRENT_TIMESTAMP;
    IF NEW.status <> 'confirmed' THEN
        RETURN NEW;
    END IF;
    -- Locking the rows makes two changes at the same time wait. The fixed
    -- order keeps them from waiting for each other.
    PERFORM 1 FROM ledger.transactions
    WHERE transaction_id IN (NEW.transaction_id, NEW.other_transaction_id)
    ORDER BY transaction_id FOR UPDATE;

    IF EXISTS (
        SELECT 1 FROM ledger.transactions
        WHERE transaction_id IN (NEW.transaction_id, NEW.other_transaction_id)
          AND replaced_by IS NOT NULL
    ) THEN
        RAISE EXCEPTION 'A replaced transaction cannot be linked'
            USING ERRCODE = 'check_violation';
    END IF;

    SELECT amount INTO held FROM ledger.transactions
    WHERE transaction_id = NEW.transaction_id;
    SELECT coalesce(sum(amount), 0) INTO used FROM ledger.links
    WHERE transaction_id = NEW.transaction_id
      AND status = 'confirmed' AND link_id <> NEW.link_id;
    IF used + NEW.amount > held THEN
        RAISE EXCEPTION 'The links use more than the payment'
            USING ERRCODE = 'check_violation';
    END IF;

    IF NEW.other_transaction_id IS NOT NULL THEN
        SELECT amount INTO held FROM ledger.transactions
        WHERE transaction_id = NEW.other_transaction_id;
        SELECT coalesce(sum(amount), 0) INTO used FROM ledger.links
        WHERE other_transaction_id = NEW.other_transaction_id
          AND status = 'confirmed' AND link_id <> NEW.link_id;
        IF used + NEW.amount > held THEN
            RAISE EXCEPTION 'The links use more than the other transaction'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

-- The same as in 0036, without the replaced rows.
CREATE OR REPLACE VIEW ledger.v_transactions AS
WITH periods AS (
    -- Some card readers store no period, so use the dates of the rows.
    SELECT b.institution_code,
           coalesce(b.statement_period_start, r.first_day) AS first_day,
           coalesce(b.statement_period_end, r.last_day) AS last_day
    FROM source.bookkeeper_tracker AS b
    LEFT JOIN LATERAL (
        SELECT min(s.transaction_date) AS first_day,
               max(s.transaction_date) AS last_day
        FROM source.source_tracker AS s
        WHERE s.statement_uuid = b.statement_uuid
    ) AS r ON true
    WHERE b.status = 'COMPLETED'
      AND b.statement_type IN ('bank_account', 'credit_card')
)
SELECT t.transaction_id, t.part_no, t.transaction_date,
       coalesce(s.institution_code, n.institution_code, 'cash')
           AS institution_code,
       coalesce(s.statement_type, n.statement_type, 'cash') AS statement_type,
       t.direction, t.amount, t.currency, t.description,
       c.type, c.category, c.sub_category,
       t.status, t.decided_by, t.reason, t.note,
       CASE
           WHEN t.cash_id IS NOT NULL THEN 'cash'
           WHEN num_nulls(t.source_record_id, t.notification_id) = 0
               THEN 'matched'
           WHEN t.source_record_id IS NOT NULL THEN 'statement only'
           WHEN EXISTS (
               SELECT 1 FROM periods AS p
               WHERE p.institution_code = n.institution_code
                 AND t.transaction_date BETWEEN p.first_day AND p.last_day
           ) THEN 'review'
           ELSE 'unmatched'
       END AS match_state,
       num_nonnulls(t.source_record_id, t.cash_id) > 0 AS is_final,
       t.source_record_id, t.notification_id, t.cash_id, t.rule_id
FROM ledger.transactions AS t
LEFT JOIN source.source_tracker AS s
       ON s.source_record_id = t.source_record_id
LEFT JOIN source.transaction_notifications AS n
       ON n.notification_id = t.notification_id
LEFT JOIN ledger.categories AS c ON c.category_id = t.category_id
WHERE t.replaced_by IS NULL;
