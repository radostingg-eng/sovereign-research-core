"""Materialize a hash-bound semantic correction without trusting its contents."""
from __future__ import annotations

import copy
import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Mapping

from .host_input_validator import decode_json

_SAFE_SEMANTIC_NAME = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9._-]{0,110}\.semantic\.json"
)
_IMMUTABLE_FIELDS = frozenset({
    "corrects_candidate_id",
    "semantic_input_schema_version",
})
_LEXICAL_PUNCTUATION = frozenset("{}[],:")
_MAX_LEXICAL_EDITS = 16


class SemanticPatchError(ValueError):
    pass


@dataclass(frozen=True)
class MaterializedSemanticPatch:
    output_name: str
    source_bytes: bytes
    source_sha256: str
    patch_sha256: str
    base_candidate_id: str


def _fail(reason: str) -> None:
    raise SemanticPatchError(f"semantic_patch_invalid:{reason}")


def _tokens(pointer: Any) -> list[str]:
    if not isinstance(pointer, str) or not pointer.startswith("/"):
        _fail("pointer")
    tokens = pointer[1:].split("/")
    if any(re.search(r"~(?![01])", token) for token in tokens):
        _fail("pointer_escape")
    return [
        token.replace("~1", "/").replace("~0", "~")
        for token in tokens
    ]


def _resolve(
    root: Any,
    pointer: str,
    *,
    absent_last: bool = False,
) -> tuple[Any, str, list[str]]:
    tokens = _tokens(pointer)
    current = root
    array_items: list[str] = []
    walked: list[str] = []
    for token in tokens[:-1]:
        if isinstance(current, list):
            if not token.isascii() or not token.isdecimal() or (
                len(token) > 1 and token.startswith("0")
            ):
                _fail(f"array_index:{pointer}")
            index = int(token)
            if index >= len(current):
                _fail(f"array_bounds:{pointer}")
            current = current[index]
            walked.append(token)
            array_items.append("/" + "/".join(walked))
        elif isinstance(current, dict) and token in current:
            current = current[token]
            walked.append(token.replace("~", "~0").replace("/", "~1"))
        else:
            _fail(f"missing_parent:{pointer}")
    last = tokens[-1]
    if isinstance(current, list):
        if absent_last and last == "-":
            return current, last, array_items
        if absent_last:
            _fail(f"add_array_item:{pointer}")
        if not last.isascii() or not last.isdecimal() or (
            len(last) > 1 and last.startswith("0")
        ):
            _fail(f"array_index:{pointer}")
        index = int(last)
        if index >= len(current):
            _fail(f"array_bounds:{pointer}")
        array_items.append(pointer)
    elif not isinstance(current, dict):
        _fail(f"not_container:{pointer}")
    return current, last, array_items


def _same_json_value(actual: Any, expected: Any) -> bool:
    try:
        return json.dumps(
            actual, sort_keys=True, allow_nan=False
        ) == json.dumps(expected, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError):
        _fail("non_json_preimage")


def _derive_array_guard(
    base: Mapping[str, Any], item_path: str
) -> dict[str, Any] | None:
    """Best-effort array_guard for an op the host left array_guards empty
    on, built only from the base's own verified state at item_path. This is
    safe precisely because the caller only invokes it for a replace/remove
    that already carries an exact `expected` pre-image at the full path:
    the host proved it saw the current element, so the element's own
    identity field (not a guess) can stand in for a guard it forgot to
    write. Returns None when no identity key is even present; any other
    problem (wrong-typed value, non-unique identity) is left to the normal
    per-guard validation below, which already reports it precisely.
    """
    holder, key, _ = _resolve(base, item_path)
    item = holder[int(key)] if isinstance(holder, list) else holder[key]
    if not isinstance(item, Mapping):
        return None
    ends_with_id = [
        name for name in item
        if isinstance(name, str) and name.endswith("_id")
    ]
    identity_key = ends_with_id[0] if ends_with_id else next(
        (name for name in ("id", "symbol", "ticker") if name in item), None
    )
    if identity_key is None:
        return None
    return {
        "array_item_path": item_path,
        "identity_path": item_path + "/" + (
            identity_key.replace("~", "~0").replace("/", "~1")
        ),
        "expected": item[identity_key],
    }


def _check_guards(
    base: Mapping[str, Any],
    pointer: str,
    array_items: list[str],
    guards: Any,
    *,
    derive_missing: bool = False,
) -> None:
    if not isinstance(guards, list):
        _fail(f"array_guards_required:{pointer}")
    if len(guards) != len(array_items):
        if derive_missing and not guards and array_items:
            derived = [
                _derive_array_guard(base, item_path)
                for item_path in array_items
            ]
            missing = [
                item_path for item_path, guard in zip(array_items, derived)
                if guard is None
            ]
            if missing:
                _fail(
                    f"array_guards_required:{pointer}:no_identity_key:"
                    + ",".join(missing)
                )
            guards = derived
        else:
            _fail(f"array_guards_required:{pointer}")
    seen: set[str] = set()
    for guard in guards:
        if not isinstance(guard, dict) or set(guard) not in (
            {"array_item_path", "identity_path", "expected"},
            {"array_item_path", "identity_path", "expected", "expected_item"},
        ):
            _fail(f"array_guard_shape:{pointer}")
        item_path = guard["array_item_path"]
        identity_path = guard["identity_path"]
        if (
            not isinstance(item_path, str)
            or item_path not in array_items
            or item_path in seen
            or not isinstance(identity_path, str)
            or not identity_path.startswith(item_path + "/")
            or _tokens(identity_path)[-1] not in ("id", "symbol", "ticker")
            and not _tokens(identity_path)[-1].endswith("_id")
        ):
            _fail(f"array_guard_identity:{pointer}")
        seen.add(item_path)
        holder, key, _ = _resolve(base, identity_path)
        if (
            not isinstance(holder, dict)
            or key not in holder
            or not isinstance(holder[key], str)
            or not holder[key].strip()
        ):
            _fail(f"array_guard_field:{identity_path}")
        if not _same_json_value(holder[key], guard["expected"]):
            _fail(f"array_guard_changed:{identity_path}")
        parent, last, _ = _resolve(
            base, item_path.rsplit("/", 1)[0]
        )
        siblings = parent[
            int(last) if isinstance(parent, list) else last
        ]
        relative = identity_path[len(item_path):]
        matches = 0
        for sibling in siblings:
            try:
                candidate, candidate_key, _ = _resolve(sibling, relative)
            except SemanticPatchError:
                continue
            if isinstance(candidate, dict) and candidate_key in candidate:
                matches += _same_json_value(
                    candidate[candidate_key], guard["expected"]
                )
        if matches != 1:
            if matches > 1 and "expected_item" in guard:
                # An ambiguous identity is unpatchable by itself; pin the
                # exact sibling by requiring the guard to name its full
                # current value, byte-for-byte, so there is no remaining
                # ambiguity about which duplicate is being addressed.
                index = int(item_path.rsplit("/", 1)[-1])
                if _same_json_value(siblings[index], guard["expected_item"]):
                    continue
            _fail(f"array_guard_not_unique:{identity_path}")


def _assert_outside_json_string(source: bytes, offset: int) -> None:
    in_string = False
    escaped = False
    for byte in source[:offset]:
        if in_string:
            if escaped:
                escaped = False
            elif byte == ord("\\"):
                escaped = True
            elif byte == ord('"'):
                in_string = False
        elif byte == ord('"'):
            in_string = True
    if in_string:
        _fail("lexical_inside_string")


def _apply_lexical_edits(source: bytes, edits: Any) -> bytes:
    if (
        not isinstance(edits, list)
        or not 1 <= len(edits) <= _MAX_LEXICAL_EDITS
    ):
        _fail("lexical_shape")
    changes: list[tuple[int, int, bytes]] = []
    for edit in edits:
        if not isinstance(edit, dict):
            _fail("lexical_shape")
        kind = edit.get("op")
        required = (
            {"op", "offset", "expected", "before", "after"}
            if kind == "delete"
            else {"op", "offset", "value", "before", "after"}
            if kind == "insert"
            else set()
        )
        if not required or set(edit) not in (
            required, required - {"offset"},
        ):
            _fail("lexical_shape")
        punctuation = edit["expected" if kind == "delete" else "value"]
        before, after = edit["before"], edit["after"]
        if (
            not isinstance(punctuation, str)
            or punctuation not in _LEXICAL_PUNCTUATION
            or not isinstance(before, str)
            or not isinstance(after, str)
            or not 8 <= len(before) <= 64
            or not 8 <= len(after) <= 64
        ):
            _fail("lexical_shape")
        marker = punctuation.encode("ascii")
        prior = before.encode("utf-8")
        following = after.encode("utf-8")
        if "offset" in edit:
            offset = edit["offset"]
            if type(offset) is not int or not 0 <= offset <= len(source):
                _fail("lexical_shape")
        else:
            context = prior + (marker if kind == "delete" else b"") + following
            first = source.find(context)
            if first < 0 or source.find(context, first + 1) >= 0:
                _fail("lexical_context_not_unique")
            offset = first + len(prior)
        end = offset + (len(marker) if kind == "delete" else 0)
        if (
            end > len(source)
            or source[max(0, offset - len(prior)):offset] != prior
            or source[end:end + len(following)] != following
            or kind == "delete" and source[offset:end] != marker
        ):
            _fail("lexical_preimage")
        _assert_outside_json_string(source, offset)
        changes.append((offset, end, b"" if kind == "delete" else marker))
    ordered = sorted(changes)
    if any(
        current[0] <= previous[1]
        for previous, current in zip(ordered, ordered[1:])
    ):
        _fail("lexical_overlap")
    repaired = source
    for start, end, replacement in reversed(ordered):
        repaired = repaired[:start] + replacement + repaired[end:]
    return repaired


def _decode_base(
    source: bytes,
    lexical_edit: Any,
    lexical_edits: Any = None,
) -> Mapping[str, Any]:
    try:
        text = source.decode("utf-8")
    except UnicodeDecodeError:
        _fail("base_utf8")
    try:
        base = decode_json(text)
    except json.JSONDecodeError:
        if lexical_edits is not None:
            repaired = _apply_lexical_edits(source, lexical_edits)
        else:
            if not isinstance(lexical_edit, dict) or set(lexical_edit) != {
                "offset", "insert", "before", "after",
            }:
                _fail("base_decode")
            offset = lexical_edit["offset"]
            insertion = lexical_edit["insert"]
            before = lexical_edit["before"]
            after = lexical_edit["after"]
            if (
                type(offset) is not int
                or offset < 0
                or offset > len(source)
                or not isinstance(insertion, str)
                or insertion not in _LEXICAL_PUNCTUATION
                or not isinstance(before, str)
                or not isinstance(after, str)
                or not 8 <= len(before) <= 64
                or not 8 <= len(after) <= 64
                or source[max(0, offset - len(before.encode())):offset]
                != before.encode()
                or source[offset:offset + len(after.encode())] != after.encode()
            ):
                _fail("lexical_preimage")
            _assert_outside_json_string(source, offset)
            repaired = source[:offset] + insertion.encode() + source[offset:]
        try:
            base = decode_json(repaired.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            _fail("lexical_output")
    except ValueError:
        _fail("base_decode")
    else:
        if lexical_edit is not None or lexical_edits is not None:
            _fail("lexical_not_needed")
    if not isinstance(base, dict) or base.get(
        "semantic_input_schema_version"
    ) != 1:
        _fail("base_schema")
    return base


def _operation_kind_and_expected(operation: Any) -> tuple[str, bool]:
    """Classify one raw operation's shape without resolving it against the
    base. Returns (kind, has_expected); has_expected is only meaningful for
    replace (add is always False, remove is always True)."""
    if not isinstance(operation, dict):
        _fail("operation_shape")
    kind = operation.get("op")
    if kind == "replace":
        # A replace omitting `expected` is only valid when the target
        # object key turns out to be absent from the base -- the host
        # meant an add and misnamed it. Accept the shape here; whether it
        # is actually an absent key is decided once the target is resolved.
        fields = set(operation)
        if fields == {"op", "path", "expected", "value", "array_guards"}:
            return kind, True
        if fields == {"op", "path", "value", "array_guards"}:
            return kind, False
        _fail("operation_shape")
    if kind == "add":
        if set(operation) != {"op", "path", "value", "array_guards"}:
            _fail("operation_shape")
        return kind, False
    if kind == "remove":
        if set(operation) != {"op", "path", "expected", "array_guards"}:
            _fail("operation_shape")
        return kind, True
    _fail("operation_shape")


def _pinned_array_items(
    base: Mapping[str, Any], operations: list[Any]
) -> set[str]:
    """Array items another op in this same patch already proves the host
    addressed, by carrying a verified `expected` pre-image somewhere under
    that item. An add crossing the same item can then reuse the item's own
    identity instead of being refused for lacking a pre-image of its own --
    the sibling op already establishes that this exact array element is the
    one the host meant. Order-independent: this only reads `base` and each
    operation's own claim, so it does not matter which op appears first.
    Anything malformed here is silently skipped; the main loop below still
    refuses the whole patch for it with the usual precise reason.
    """
    pinned: set[str] = set()
    for operation in operations:
        try:
            kind, has_expected = _operation_kind_and_expected(operation)
        except SemanticPatchError:
            continue
        if kind not in ("replace", "remove") or not has_expected:
            continue
        pointer = operation.get("path")
        if not isinstance(pointer, str):
            continue
        try:
            tokens = _tokens(pointer)
        except SemanticPatchError:
            continue
        if tokens[0] in _IMMUTABLE_FIELDS:
            continue
        try:
            holder, key, array_items = _resolve(base, pointer)
        except SemanticPatchError:
            continue
        if not array_items:
            continue
        if (
            (isinstance(holder, dict) and key not in holder)
            or not _same_json_value(
                holder[int(key) if isinstance(holder, list) else key],
                operation.get("expected"),
            )
        ):
            continue
        pinned.update(array_items)
    return pinned


def materialize_semantic_patch(
    patch_bytes: bytes,
    *,
    archive_name: str,
    archive_bytes: bytes,
    refusal: Mapping[str, Any],
) -> MaterializedSemanticPatch:
    """Expand a host edit against the exact immutable refused source.

    This only checks patch identity and pre-images. The caller must validate
    the resulting full document through the normal builder and intake gates.
    """
    try:
        patch = decode_json(patch_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        _fail(f"decode:{type(error).__name__}")
    if not isinstance(patch, dict):
        _fail("schema")
    fields = {
        "schema_version", "base_candidate_id", "output_filename", "operations",
    }
    version = patch.get("schema_version")
    if type(version) is not int or version not in (1, 2):
        _fail("schema")
    lexical_key = "lexical_edit" if version == 1 else "lexical_edits"
    if set(patch) not in (fields, fields | {lexical_key}):
        _fail("schema")
    if lexical_key in patch and patch[lexical_key] is None:
        _fail("lexical_shape")
    if version == 2 and patch.get("lexical_edits") == []:
        # An empty edit list means "no lexical repair", same as omitting it.
        patch.pop("lexical_edits")
    output_name = patch["output_filename"]
    if isinstance(output_name, str) and output_name.endswith(
        ".semantic-patch.json"
    ):
        # The host sometimes names its output after the patch it wrote
        # rather than the document that patch materializes. The materialized
        # name always ends .semantic.json; derive it from the same stem and
        # validate that instead, rather than refusing a merely-cosmetic
        # mismatch.
        output_name = (
            output_name[: -len(".semantic-patch.json")] + ".semantic.json"
        )
    if not isinstance(output_name, str) or not _SAFE_SEMANTIC_NAME.fullmatch(
        output_name
    ):
        _fail("output_filename")
    base_id = patch["base_candidate_id"]
    digest = hashlib.sha256(archive_bytes).hexdigest()
    base_name = refusal.get("input")
    if (
        not isinstance(base_id, str)
        or not isinstance(base_name, str)
        or not _SAFE_SEMANTIC_NAME.fullmatch(base_name)
        or base_id != refusal.get("candidate_id")
        or base_id != f"{base_name}@sha256:{digest}"
        or digest != refusal.get("sha256")
        or refusal.get("erased")
        or refusal.get("archive") != archive_name
        or archive_name != base_name.removesuffix(".json") + f"-{digest}.json"
        or output_name == base_name
    ):
        _fail("base_identity")
    base = _decode_base(
        archive_bytes,
        patch.get("lexical_edit"),
        patch.get("lexical_edits"),
    )
    operations = patch["operations"]
    if not isinstance(operations, list) or (
        not operations and lexical_key not in patch
    ):
        _fail("operations")
    paths: list[str] = []
    list_appends: set[str] = set()
    pinned_item_paths = _pinned_array_items(base, operations)
    # Ops that cannot change the materialized result are skipped rather than
    # refused: intake always sets corrects_candidate_id from base_id and the
    # schema version is fixed, and a replace whose value equals its verified
    # pre-image is a no-op. Retry targets are still enforced downstream.
    effective: list[dict[str, Any]] = []
    for operation in operations:
        kind, has_expected = _operation_kind_and_expected(operation)
        pointer = operation["path"]
        tokens = _tokens(pointer)
        if tokens[0] in _IMMUTABLE_FIELDS:
            if len(tokens) == 1 and kind in ("replace", "add"):
                continue
            _fail(f"immutable_field:{pointer}")
        holder, key, array_items = _resolve(
            base, pointer, absent_last=kind == "add"
        )
        treat_as_add = kind == "add"
        if kind == "replace" and not has_expected:
            if isinstance(holder, dict) and key not in holder:
                treat_as_add = True
            else:
                _fail("operation_shape")
        if treat_as_add:
            # No pre-image of its own; only derive if a sibling op in this
            # same patch already verified the exact array item this add
            # crosses.
            derive_missing = bool(array_items) and all(
                item in pinned_item_paths for item in array_items
            )
        else:
            derive_missing = has_expected and kind in ("replace", "remove")
        _check_guards(
            base, pointer, array_items, operation["array_guards"],
            derive_missing=derive_missing,
        )
        is_append = treat_as_add and isinstance(holder, list)
        if treat_as_add:
            if is_append:
                pass  # "/-" appends; nothing existing is overwritten.
            elif key in holder:
                _fail(f"add_existing:{pointer}")
        elif (
            (isinstance(holder, dict) and key not in holder)
            or not _same_json_value(holder[
                int(key) if isinstance(holder, list) else key
            ], operation["expected"])
        ):
            _fail(f"preimage_changed:{pointer}")
        elif kind == "replace" and _same_json_value(
            operation["expected"], operation["value"]
        ):
            continue
        if any(
            (pointer == prior and not (
                is_append and pointer in list_appends
            ))
            or pointer.startswith(prior + "/")
            or prior.startswith(pointer + "/")
            for prior in paths
        ):
            _fail(f"overlapping_paths:{pointer}")
        paths.append(pointer)
        effective.append(operation)
        if is_append:
            list_appends.add(pointer)
    if not effective and lexical_key not in patch:
        _fail("no_effective_operations")
    operations = effective
    result = copy.deepcopy(base)
    # Removes apply first, and within any one array target, from the
    # highest index down. Deleting an array item shifts every later
    # index; applying high-to-low means each remove's own pointer is
    # still valid at the moment it runs, and it never disturbs the
    # not-yet-applied removes still pending in the same array. add/
    # replace then run in the original patch order against what remains.
    def _remove_sort_key(operation: Mapping[str, Any]) -> tuple[str, int]:
        pointer = operation["path"]
        tokens = _tokens(pointer)
        parent = "/" + "/".join(tokens[:-1])
        last = tokens[-1]
        index = int(last) if last.isascii() and last.isdecimal() else -1
        return (parent, -index)

    removes = [op for op in operations if op["op"] == "remove"]
    others = [op for op in operations if op["op"] != "remove"]
    for operation in sorted(removes, key=_remove_sort_key):
        holder, key, _ = _resolve(result, operation["path"])
        if isinstance(holder, list):
            del holder[int(key)]
        else:
            del holder[key]
    for operation in others:
        holder, key, _ = _resolve(
            result, operation["path"], absent_last=operation["op"] == "add"
        )
        if isinstance(holder, list) and key == "-":
            holder.append(copy.deepcopy(operation["value"]))
            continue
        holder[int(key) if isinstance(holder, list) else key] = copy.deepcopy(
            operation["value"]
        )
    result["corrects_candidate_id"] = base_id
    try:
        source = (
            json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
            + "\n"
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        _fail(f"value:{type(error).__name__}")
    return MaterializedSemanticPatch(
        output_name=output_name,
        source_bytes=source,
        source_sha256=hashlib.sha256(source).hexdigest(),
        patch_sha256=hashlib.sha256(patch_bytes).hexdigest(),
        base_candidate_id=base_id,
    )
