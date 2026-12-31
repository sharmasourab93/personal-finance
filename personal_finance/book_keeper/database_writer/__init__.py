"""Database persistence for extracted statements and email alerts.

Import from the modules directly. The ledger job ships only ``aurora_client``,
so this file must not load the writers or the statement readers.
"""
