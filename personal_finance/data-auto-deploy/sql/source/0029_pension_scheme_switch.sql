-- A scheme switch exchanges units at two NAVs without external cash flow.
-- Both printed legs retain their signs. The reader checks the pair together.
ALTER TABLE source.pension_source_tracker
    DROP CONSTRAINT pension_source_tracker_kind_check,
    DROP CONSTRAINT pension_fields_match_kind,
    ADD CONSTRAINT pension_source_tracker_kind_check CHECK (
        kind IN ('receipt', 'allotment', 'charge', 'holding',
                 'switch_out', 'switch_in')
    ),
    ADD CONSTRAINT pension_fields_match_kind CHECK (
        CASE WHEN kind = 'receipt' THEN
            num_nonnulls(scheme, scheme_name, nav, units) = 0
            AND num_nonnulls(description, employee_amount, employer_amount) = 3
            AND amount > 0
            AND amount = employee_amount + employer_amount
        ELSE
            num_nonnulls(scheme, scheme_name, nav, units) = 4
            AND num_nonnulls(employee_amount, employer_amount) = 0
            AND (description IS NULL) = (kind = 'holding')
            AND CASE kind
                WHEN 'charge' THEN amount <= 0 AND units <= 0
                WHEN 'switch_out' THEN amount < 0 AND units < 0
                WHEN 'switch_in' THEN amount > 0 AND units > 0
                ELSE amount >= 0 AND units >= 0
            END
        END
    );
