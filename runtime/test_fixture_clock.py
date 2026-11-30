"""A fixed wall clock for tests whose fixture means a fixed date.

A test that stamps a candidate's ``as_of`` or ``observed_at`` from the real
clock changes outcome on the day an effective-dated revision turns on
(runtime/cutover_activation.py). Such a test picks one instant and freezes
the modules that read the clock on its path: production reads it as
``datetime.now(...)`` through each module's own ``datetime`` name, which
``frozen_clock`` swaps for a subclass whose ``now``, ``utcnow`` and
``today`` return that instant. Real ``datetime`` objects still pass
``isinstance`` against the swapped name. Guard:
runtime/test_clock_independence.py.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from typing import Iterator
from unittest import mock


class _RealDatetimeCheck(type):
    def __instancecheck__(cls, obj):
        return isinstance(obj, datetime)

    def __subclasscheck__(cls, sub):
        return issubclass(sub, datetime)


def frozen_datetime(instant: datetime) -> type:
    if instant.tzinfo is None:
        raise ValueError("frozen instant must be timezone-aware")

    class Frozen(datetime, metaclass=_RealDatetimeCheck):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return instant.astimezone().replace(tzinfo=None)
            return instant.astimezone(tz)

        @classmethod
        def utcnow(cls):
            return instant.astimezone(timezone.utc).replace(tzinfo=None)

        @classmethod
        def today(cls):
            return cls.now()

    return Frozen


@contextmanager
def frozen_clock(instant: datetime, *modules) -> Iterator[type]:
    """Every ``datetime.now()`` in ``modules`` returns ``instant``."""
    frozen = frozen_datetime(instant)
    with ExitStack() as stack:
        for module in modules:
            stack.enter_context(mock.patch.object(module, "datetime", frozen))
        yield frozen
