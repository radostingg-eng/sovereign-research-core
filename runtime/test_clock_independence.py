"""No candidate fixture is stamped from the real clock.

A test that sets a candidate's ``as_of`` or ``observed_at`` from
``datetime.now()`` (or ``utcnow``, ``date.today``, ``time.time``) changes
outcome on the day an effective-dated revision turns on: 2026-10-31's
account_data cutover turned three thesis tests red at midnight. A test that
means a fixed date stamps a fixed instant and freezes the modules that read
the clock on its path (runtime/test_fixture_clock.py ``frozen_clock``, or
``patch("runtime.engine.datetime", ...)`` for journal ``created_at``). A
fixture that models a live candidate is value-free, so no dated revision
depends on it. This scan finds a clock value reaching one of those fields
directly, through a local name, or through a positional argument of a
helper in the same file whose parameter has that name.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIELDS = frozenset({"as_of", "observed_at"})
CLOCK_CALLS = frozenset({
    ("datetime", "now"), ("datetime", "utcnow"), ("date", "today"),
    ("datetime", "today"), ("time", "time"), ("time", "time_ns"),
})


def _is_clock_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call) or not isinstance(
            node.func, ast.Attribute):
        return False
    base = node.func.value
    owner = base.attr if isinstance(base, ast.Attribute) else (
        base.id if isinstance(base, ast.Name) else None)
    return (owner, node.func.attr) in CLOCK_CALLS


def _tainted(expr: ast.AST, names: set[str]) -> bool:
    return any(_is_clock_call(node) or (
        isinstance(node, ast.Name) and node.id in names)
        for node in ast.walk(expr))


def _field_params(tree: ast.Module) -> dict[str, list[str]]:
    """Helpers in this file: name -> positional parameter names."""
    params = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names = [arg.arg for arg in node.args.posonlyargs + node.args.args]
            if FIELDS & set(names):
                params[node.name] = names
    return params


def _sinks(node: ast.AST, helpers: dict[str, list[str]]):
    if isinstance(node, ast.Assign):
        for target in node.targets:
            key = target.slice if isinstance(target, ast.Subscript) else None
            if isinstance(key, ast.Constant) and key.value in FIELDS:
                yield node.value
            elif isinstance(target, ast.Attribute) and target.attr in FIELDS:
                yield node.value
    elif isinstance(node, ast.Dict):
        for key, value in zip(node.keys, node.values):
            if isinstance(key, ast.Constant) and key.value in FIELDS:
                yield value
    elif isinstance(node, ast.Call):
        for keyword in node.keywords:
            if keyword.arg in FIELDS:
                yield keyword.value
        func = node.func
        name = func.id if isinstance(func, ast.Name) else (
            func.attr if isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id in ("self", "cls") else None)
        params = helpers.get(name or "")
        if params:
            if isinstance(func, ast.Attribute) and params[:1] in (
                    ["self"], ["cls"]):
                params = params[1:]
            for param, arg in zip(params, node.args):
                if param in FIELDS:
                    yield arg


def clock_stamped_fields(source: str, filename: str = "<test>") -> list[str]:
    tree = ast.parse(source, filename)
    helpers = _field_params(tree)
    found = set()
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        names: set[str] = set()
        for node in ast.walk(function):
            if isinstance(node, ast.Assign) and _tainted(node.value, names):
                names.update(target.id for target in node.targets
                             if isinstance(target, ast.Name))
        for node in ast.walk(function):
            for value in _sinks(node, helpers):
                if _tainted(value, names):
                    found.add(f"{filename}:{value.lineno} {function.name}")
    return sorted(found)


def test_no_candidate_fixture_is_stamped_from_the_real_clock():
    found = []
    for path in sorted(ROOT.glob("*/test_*.py")):
        found += clock_stamped_fields(path.read_text("utf-8"),
                                      str(path.relative_to(ROOT)))
    assert found == [], (
        "as_of/observed_at from the real clock (freeze it: "
        "runtime/test_fixture_clock.py): " + ", ".join(found))


def test_the_scan_finds_each_way_a_clock_value_reaches_a_field():
    source = '''
def stamp(data, as_of):
    data["as_of"] = as_of

class Case:
    def persist(self, cycle_id, as_of):
        pass

    def setUp(self):
        self.as_of = iso(datetime.now(timezone.utc))

    def test_direct(self):
        data["as_of"] = datetime.now(timezone.utc).isoformat()

    def test_through_a_name(self):
        now = datetime.now(timezone.utc)
        later = now + timedelta(seconds=5)
        data["snapshot"]["as_of"] = iso(later)

    def test_dict_and_keyword(self):
        row = {"observed_at": date.today().isoformat()}
        build(as_of=time.time())

    def test_helper_positional(self):
        stamp(data, datetime.utcnow())
        self.persist("cycle-1", iso(datetime.now(timezone.utc)))

    def test_fixed_and_frozen_are_fine(self):
        now = NOW
        data["as_of"] = iso(now + timedelta(seconds=5))
        data["observed_at"] = _Clock.now().isoformat()
        stamp(data, "2026-10-31T12:00:00Z")
        unrelated = datetime.now(timezone.utc)
        build(now=unrelated)
'''
    found = sorted(line.split()[1] for line in clock_stamped_fields(source))
    assert found == [
        "setUp", "test_dict_and_keyword", "test_dict_and_keyword",
        "test_direct", "test_helper_positional", "test_helper_positional",
        "test_through_a_name"]


def test_frozen_clock_fixes_now_and_keeps_real_datetimes_valid():
    from datetime import datetime, timedelta, timezone

    from runtime import engine
    from runtime.test_fixture_clock import frozen_clock

    instant = datetime(2026, 10, 31, 12, 0, tzinfo=timezone.utc)
    with frozen_clock(instant, engine) as frozen:
        record = engine.make_record("r-1", "note", "test", {}, (), None)
        assert record["created_at"] == "2026-10-31T12:00:00+00:00"
        assert frozen.now(timezone(timedelta(hours=-4))) == instant
        assert isinstance(datetime.now(timezone.utc), engine.datetime)
    assert engine.datetime is datetime
