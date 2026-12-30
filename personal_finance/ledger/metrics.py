"""CloudWatch metrics, sent through the log.

CloudWatch reads a JSON line in the embedded metric format as metrics. The
Lambda has no route to the internet, so it cannot call CloudWatch itself.
"""

import json
from collections.abc import Callable
from time import time

NAMESPACE = "PersonalFinance/Ledger"
_UNITS = {"Seconds": "Seconds"}


class Metrics:
    def __init__(
        self, environment: str, write: Callable[[str], None] = print
    ) -> None:
        self._environment = environment
        self._write = write

    def stage(self, stage: str, **values: float) -> None:
        """Send the values under the name of the stage."""
        self._send({"Stage": stage}, values)

    def run(self, **values: float) -> None:
        self._send({}, values)

    def _send(
        self, dimensions: dict[str, str], values: dict[str, float]
    ) -> None:
        dimensions = {"Environment": self._environment, **dimensions}
        self._write(
            json.dumps(
                {
                    "_aws": {
                        "Timestamp": int(time() * 1000),
                        "CloudWatchMetrics": [
                            {
                                "Namespace": NAMESPACE,
                                "Dimensions": [list(dimensions)],
                                "Metrics": [
                                    {
                                        "Name": name,
                                        "Unit": _UNITS.get(name, "Count"),
                                    }
                                    for name in values
                                ],
                            }
                        ],
                    },
                    **dimensions,
                    **values,
                }
            )
        )
