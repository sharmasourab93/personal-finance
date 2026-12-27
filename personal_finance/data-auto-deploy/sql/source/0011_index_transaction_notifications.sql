-- Support lookups by instrument and date, and by the matched posting.
CREATE INDEX transaction_notifications_institution_type_date_idx
    ON source.transaction_notifications (institution_code, statement_type, transaction_date);
CREATE INDEX transaction_notifications_matched_record_idx
    ON source.transaction_notifications (matched_source_record_id)
    WHERE matched_source_record_id IS NOT NULL;
