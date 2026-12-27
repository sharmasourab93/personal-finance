-- Ingestion adds and compares alerts. It never changes or deletes them.
GRANT SELECT, INSERT ON source.transaction_notifications TO bookkeeper_writer;
