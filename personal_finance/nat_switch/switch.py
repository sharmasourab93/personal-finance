"""Decide what to do from the state of the network, and wait for the result.

Every action names the state that it wants. So an event that arrives twice
changes nothing the second time.
"""

from collections.abc import Callable
from dataclasses import dataclass

from nat_switch.errors import SwitchError
from nat_switch.network import OFF, ON, Instance, Network, Stack, StackBusy
from nat_switch.work import RunningWork

_PAUSE = 10
# Time to write the result before Lambda stops the function.
_RESERVE = 20


@dataclass(frozen=True)
class Result:
    """``waiting_for`` names the work that keeps the NAT on."""

    state: str
    changed: bool
    waiting_for: str | None = None


class Clock:
    """Waits, but never past the time limit of the Lambda."""

    def __init__(
        self,
        seconds_left: Callable[[], float],
        sleep: Callable[[float], None],
    ) -> None:
        self._seconds_left = seconds_left
        self._sleep = sleep

    def wait(self, seconds: float = _PAUSE) -> None:
        # CloudFormation continues without this function. The next event reads
        # the result.
        if self._seconds_left() < seconds + _RESERVE:
            raise SwitchError("out_of_time")
        self._sleep(seconds)


class NatSwitch:
    def __init__(
        self,
        network: Network,
        work: RunningWork,
        instance_types: tuple[str, ...],
        clock: Clock,
    ) -> None:
        self._network = network
        self._work = work
        self._types = instance_types
        self._clock = clock

    def turn_on(self) -> Result:
        stack = self._settled()
        if stack.is_on:
            started = self._make_it_work(stack)
            return Result("on", changed=started)
        self._clean_up(stack)
        for instance_type in self._types:
            stack = self._update(stack, ON, instance_type)
            if stack.is_on:
                self._make_it_work(stack)
                return Result("on", changed=True)
            reason = self._network.failure()
            # Another size can be free in the same zone. Nothing else gets
            # better by trying again.
            if reason != "no_capacity":
                raise SwitchError(reason)
        raise SwitchError("no_capacity")

    def turn_off(self) -> Result:
        stack = self._settled()
        was_on = stack.is_on
        if was_on:
            busy = self._work.find()
            if busy is not None:
                return Result("on", changed=False, waiting_for=busy)
            stack = self._update(stack, OFF)
            if stack.is_on:
                raise SwitchError(self._network.failure())
        self._clean_up(stack)
        return Result("off", changed=was_on)

    def confirm_off(self) -> Result:
        """Report a NAT that costs money although it should be gone."""
        stack = self._settled()
        if stack.is_on:
            raise SwitchError("nat_still_on")
        self._clean_up(stack)
        return Result("off", changed=False)

    def _settled(self) -> Stack:
        """Wait for an update that someone else or an earlier start began."""
        while (stack := self._network.stack()).is_changing:
            self._clock.wait()
        return stack

    def _update(
        self, stack: Stack, mode: str, instance_type: str | None = None
    ) -> Stack:
        while stack.mode != mode:
            try:
                self._network.request(stack, mode, instance_type)
            except StackBusy:
                self._clock.wait()
                stack = self._settled()
                continue
            self._clock.wait()
            return self._settled()
        return stack

    def _make_it_work(self, stack: Stack) -> bool:
        """Check the NAT itself, because a person can stop or delete it."""
        started = False
        while True:
            instance = self._network.instance()
            if instance is None:
                raise SwitchError("nat_instance_missing")
            if instance.state == "stopped":
                # Start it once. If it stops again, it has a problem.
                if started:
                    raise SwitchError("nat_unhealthy")
                self._network.start(instance)
                started = True
            elif instance.state == "running":
                # A new NAT has already reported that it works.
                if not started or instance.health != "initializing":
                    break
            self._clock.wait()
        self._check_working(stack, instance)
        return started

    def _check_working(self, stack: Stack, instance: Instance) -> None:
        if instance.health == "impaired":
            raise SwitchError("nat_unhealthy")
        if not self._network.is_routed(stack, instance):
            raise SwitchError("nat_route_missing")

    def _clean_up(self, stack: Stack) -> None:
        """CloudFormation can give up on a deletion and still report success."""
        if self._network.has_instance_left():
            raise SwitchError("nat_instance_left")
        self._network.remove_dead_routes(stack)
