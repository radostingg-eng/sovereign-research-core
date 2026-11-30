#!/bin/bash
set -u

repo="${1:?executor repository path is required}"
max_jitter="${HOSTCYCLE_MAX_JITTER_SECONDS:-150}"
python_bin="${PYTHON_BIN:-python3}"
git_sync_python="${GIT_SYNC_PYTHON_BIN:-$python_bin}"

if ! command -v "$python_bin" >/dev/null 2>&1; then
  echo "hostcycle Python is not executable: $python_bin"
  exit 1
fi
if ! "$python_bin" -c '
import sys
raise SystemExit(0 if sys.version_info >= (3, 12) else 1)
'; then
  echo "hostcycle requires Python 3.12 or newer: $python_bin"
  exit 1
fi
echo "hostcycle python: $("$python_bin" -c 'import platform,sys; print(f"{sys.executable} {platform.python_version()}")')"

case "$max_jitter" in
  ''|*[!0-9]*)
    echo "HOSTCYCLE_MAX_JITTER_SECONDS must be a non-negative integer"
    exit 1
    ;;
esac

if [ "$max_jitter" -gt 0 ]; then
  sleep "$((RANDOM % (max_jitter + 1)))"
fi

if [ "${SOVEREIGN_PROFILE_LOCK_HELD:-0}" != "1" ]; then
  lock_timeout="${SOVEREIGN_PROFILE_LOCK_TIMEOUT_SECONDS:-540}"
  python_path="$repo${PYTHONPATH:+:$PYTHONPATH}"
  exec env \
    HOSTCYCLE_MAX_JITTER_SECONDS=0 \
    PYTHONPATH="$python_path" \
    "$python_bin" -m ops.profile_lock \
      --lock "$repo/.git/sovereign-profile.lock" \
      --timeout "$lock_timeout" \
      -- /bin/bash "$0" "$repo"
fi

cd "$repo" || exit 1

"$git_sync_python" -m ops.git_sync --repo "$repo" --check-only || {
  echo "unfinished rebase state; refusing to alter executor checkout"
  exit 1
}

publish_pending() {
  local unexpected
  # The schedule watchdog owns this append-only ledger and AuditJournal's
  # adjacent lock. No other runs/ path is routine publisher output.
  unexpected="$(
    git status --porcelain=v1 --untracked-files=all |
      sed 's/^...//' |
      grep -Ev \
        '^(audit/|tool_artifacts/|research_inbox/|host_input/FEEDBACK\.json$|host_input/NEXT_RUN\.json$|theses/[A-Z0-9][A-Z0-9.]{0,11}\.md$|runs/SCHEDULE_EVENTS\.jsonl(\.lock)?$)' \
        || true
  )"
  if [ -n "$unexpected" ]; then
    echo "unexpected dirty files; refusing to alter executor checkout:"
    echo "$unexpected"
    return 1
  fi

  git add -A audit/
  if [ -d tool_artifacts ]; then
    git add -A tool_artifacts/
  fi
  if [ -f host_input/FEEDBACK.json ]; then
    git add host_input/FEEDBACK.json
  fi
  if [ -f host_input/NEXT_RUN.json ]; then
    git add host_input/NEXT_RUN.json
  fi
  if [ -d research_inbox ]; then
    git add -A research_inbox/
  fi
  # Thesis versions rendered from the journal (runtime/theses.py).
  if [ -d theses ]; then
    git add -A theses/
  fi
  if [ -f runs/SCHEDULE_EVENTS.jsonl ]; then
    git add runs/SCHEDULE_EVENTS.jsonl
  fi
  if ! git diff --cached --quiet; then
    git commit -q -m "audit: recover pending cycle result and host feedback" ||
      return 1
  fi
}

# A prior process may have stopped after writing a receipt but before its
# commit. Preserve that evidence before attempting a pull.
publish_pending || exit 1

git switch --quiet main || {
  echo "cannot switch the dedicated executor checkout to main"
  exit 1
}
"$git_sync_python" -m ops.git_sync --repo "$repo" || {
  echo "pull failed; refusing to execute against a stale tree"
  exit 1
}

run_code=0
"$python_bin" -m runtime.run_host_cycle \
  --input-dir host_input --executor-origin local_primary ||
  run_code=$?
watchdog_code=0
"$python_bin" -m ops.run_schedule_watchdog \
  --profile-root . \
  --workflow-version 2 ||
  watchdog_code=$?
if [ "$run_code" -eq 0 ] && [ "$watchdog_code" -ne 0 ]; then
  run_code=$watchdog_code
fi

feedback_code=0
"$python_bin" -m runtime.run_host_cycle \
  --input-dir host_input \
  --refresh-feedback-only ||
  feedback_code=$?
if [ "$run_code" -eq 0 ] && [ "$feedback_code" -ne 0 ]; then
  run_code=$feedback_code
fi

"$python_bin" -m runtime.integrity || {
  echo "integrity failed; refusing to publish cycle changes"
  exit 1
}

publish_pending || {
  echo "commit failed; cycle changes remain unpublished"
  exit 1
}

if [ -n "$(git log origin/main..HEAD --oneline 2>/dev/null)" ]; then
  "$git_sync_python" -m ops.git_sync --repo "$repo" --push-only || {
      echo "push failed after rebase; the receipt exists only in executor clone"
      exit 1
  }
fi

exit "$run_code"
