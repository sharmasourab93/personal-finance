DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bookkeeper_writer') THEN
        CREATE ROLE bookkeeper_writer LOGIN;
    END IF;
END;
$$;

GRANT USAGE ON SCHEMA source TO bookkeeper_writer;
GRANT SELECT, INSERT, UPDATE ON
    source.bookkeeper_messages, source.bookkeeper_tracker
    TO bookkeeper_writer;
GRANT INSERT ON source.source_tracker TO bookkeeper_writer;
GRANT USAGE ON SEQUENCE source.source_tracker_source_record_id_seq
    TO bookkeeper_writer;
