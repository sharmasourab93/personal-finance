-- Reviewed: procedural code
--
-- The login of the ledger job. It reads the source schema and writes only to
-- the ledger. It cannot delete anything, and it cannot change categories, rules,
-- accounts, assets or dues, which a person decides. Its password is set outside
-- this repository.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ledger_writer') THEN
        CREATE ROLE ledger_writer LOGIN;
    END IF;
END;
$$;

GRANT USAGE ON SCHEMA source, ledger TO ledger_writer;
GRANT SELECT ON ALL TABLES IN SCHEMA source TO ledger_writer;
GRANT SELECT ON ALL TABLES IN SCHEMA ledger TO ledger_writer;
GRANT INSERT, UPDATE ON
    ledger.transactions, ledger.links, ledger.cash_transactions,
    ledger.fixed_deposits, ledger.runs, ledger.run_stages, ledger.open_records
    TO ledger_writer;
-- The triggers on transactions write the history.
GRANT INSERT ON ledger.decisions TO ledger_writer;
