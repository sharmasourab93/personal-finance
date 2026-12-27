-- Keep email alerts out of the statement summary. Without this they appear as
-- empty statements. Creates the view if 0007 was never applied, and replaces
-- 0007, which must not be run after this file.
-- One row per statement revision, including failed attempts and validated empty
-- statements.
CREATE OR REPLACE VIEW source.v_statement_summary AS
WITH totals AS (
    SELECT
        b.statement_uuid,
        b.status,
        COALESCE(b.statement_type, CASE
            WHEN min(t.statement_type) = max(t.statement_type) THEN min(t.statement_type)
        END) AS statement_type,
        count(t.source_record_id) AS transaction_count,
        CASE WHEN min(t.currency) = max(t.currency) THEN min(t.currency) END AS currency,
        count(*) FILTER (WHERE t.direction NOT IN ('debit', 'credit')) AS other_rows,
        COALESCE(sum(t.amount) FILTER (WHERE t.direction = 'debit'), 0) AS debits,
        COALESCE(sum(t.amount) FILTER (WHERE t.direction = 'credit'), 0) AS credits,
        b.statement_metadata ->> 'reported_debit_total' AS reported_debits,
        b.statement_metadata ->> 'reported_credit_total' AS reported_credits,
        b.statement_metadata ->> 'reported_transaction_count' AS reported_count
    FROM source.bookkeeper_tracker AS b
    LEFT JOIN source.source_tracker AS t USING (statement_uuid)
    WHERE b.document_type = 'STATEMENT'
    GROUP BY b.statement_uuid
), summary AS (
    -- Never present a failed read as zero activity or add different currencies.
    SELECT *,
        status = 'COMPLETED' AND (currency IS NOT NULL OR transaction_count = 0)
            AS can_total
    FROM totals
)
SELECT
    statement_uuid,
    status,
    statement_type,
    transaction_count,
    currency,
    CASE WHEN can_total THEN debits END AS total_debits,
    CASE WHEN can_total THEN credits END AS total_credits,
    CASE WHEN can_total AND other_rows = 0 THEN
        CASE statement_type
            WHEN 'bank_account' THEN credits - debits
            WHEN 'credit_card' THEN debits - credits
        END
    END AS net_movement,
    CASE
        WHEN NOT can_total OR other_rows > 0 THEN 'NOT_CHECKED'
        WHEN reported_debits ~ '^[0-9]+([.][0-9]+)?$'
         AND reported_credits ~ '^[0-9]+([.][0-9]+)?$'
         AND (reported_count IS NULL OR reported_count ~ '^[0-9]+$') THEN
            CASE WHEN debits = reported_debits::numeric
                   AND credits = reported_credits::numeric
                   AND (reported_count IS NULL OR transaction_count = reported_count::numeric)
                THEN 'MATCHED' ELSE 'MISMATCH'
            END
        ELSE 'NOT_CHECKED'
    END AS reconciliation_status
FROM summary;

COMMENT ON COLUMN source.v_statement_summary.net_movement IS
    'Change in bank balance or card debt before any statement-level rounding.';
