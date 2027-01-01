# NAT switch

Creates the NAT instance before the monthly work, and deletes it after, so that it costs nothing in between.

- **Takes:** an event that names the wanted state: `on`, `off` or `confirm off`.
- **Gives:** the network with or without its NAT instance and the default routes of the private subnets.
- **Runs as:** an AWS Lambda outside the VPC, because it must also work while there is no NAT.

It does the same as the workflow **Deploy Personal Finance Network** with `NatInstanceSingle` or `None`, but by schedule. It
updates the same CloudFormation stack and changes only the mode and the size of the instance. All other settings stay.

## How it works in brief

```mermaid
flowchart LR
    event["Event:<br/>on or off"] --> state["Read the stack.<br/>Wait if it is<br/>changing"]
    state -->|"already right"| done["Change nothing"]
    state -->|"on"| create["Create the NAT,<br/>wait for its signal,<br/>check its routes"]
    state -->|"off"| work{"Is work<br/>running?"}
    work -->|"no"| delete["Delete the NAT,<br/>check that nothing<br/>is left"]
    work -->|"yes"| later["Keep it until<br/>the next event"]
```

| On the 25th, India time | Event |
|---|---|
| 01:30, and again at 01:45 | `NAT_ON`. The second one changes nothing if the first one worked. |
| 02:00 to about 03:00 | The scans, BookKeeper and the ledger |
| 04:00, 05:00 and 06:00 | `NAT_OFF`. It waits for the next time if work is still running. |
| 06:30 | `NAT_CONFIRM_OFF`, which fails and raises an alarm if a NAT is left |

## What can go wrong

| Problem | What happens |
|---|---|
| An event arrives twice, or late | Each event names a state, so the second one changes nothing. An event older than 10 minutes is dropped. |
| The instance runs, but forwards nothing | It must signal that its setup worked. Without the signal, CloudFormation undoes the change. |
| AWS has no room for the instance | The second size in the template is tried once. |
| Another update is running | It waits, reads the state again and then decides. |
| A person stopped or deleted the instance | A stopped one is started. For a deleted one, send `NAT_OFF` and then `NAT_ON`. |
| An old default route is in the way | It is removed only if its target no longer exists. |
| Work is running, or cannot be checked | The NAT stays. |
| CloudFormation could not delete the instance | It fails with `nat_instance_left`, so that the cost is noticed. |
| Another kind of NAT is in use, or the stack is broken | It changes nothing and fails. |
| Its 15 minutes are over | CloudFormation continues without it, and the next event reads the result. |

Every failure has a fixed [reason](../../docs/monitoring.md#nat-switch) and an alarm.

## What is in this folder

| Path | Contents |
|---|---|
| [`lambda_handler.py`](lambda_handler.py) | The entry point, and one log line for each result |
| [`switch.py`](switch.py) | Decides what to do from the state, without AWS |
| [`network.py`](network.py) | Every request about the stack, the instance and the routes |
| [`work.py`](work.py) | Looks for waiting messages and running Lambdas |
| [`errors.py`](errors.py) | The fixed reasons |

## Use and test

```shell
python -m pytest tests/nat_switch        # from the repository root
```

**Switch it by hand:** send `NAT_ON` or `NAT_OFF` with the workflow **Invoke Scheduled Event**. Do this before you upload a
file or start the ledger on another day, because both need the NAT. Nothing else deletes it before the next 25th.

**Before the first use,** run **Deploy Personal Finance Network** once, because the switch needs the newest template.

## Read more

- [Architecture: where it runs](../../docs/architecture.md#8-where-it-runs)
- Infrastructure: [Lambda](../../infra/cfn/nat-switch-lambda.yml), [network](../../infra/cfn/network.yml),
  [schedules](../../infra/cfn/eventbridge.yml)
