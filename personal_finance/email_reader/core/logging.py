"""Configure standard logging for the email reader's entry points."""

import logging


def configure_logging(level: int = logging.DEBUG) -> None:
    """Use the host's handlers, with a console fallback for local runs."""
    logging.basicConfig(
        format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    logging.getLogger("email_reader").setLevel(level)
