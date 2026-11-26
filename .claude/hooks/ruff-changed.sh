#!/bin/sh
# PostToolUse hook for Bash: format and auto-fix the Python files a shell
# command changed, since ruff-fix.sh only sees files edited with Edit or Write.
# Looks only at files git reports as modified or new; never blocks (exits 0).
root="${CLAUDE_PROJECT_DIR:-$(pwd)}"
ruff="$root/.venv/bin/ruff"
[ -x "$ruff" ] || exit 0
cd "$root" || exit 0
stamp="$root/.claude/.ruff-changed.stamp"
git ls-files --modified --others --exclude-standard -- '*.py' 2>/dev/null | while IFS= read -r file; do
  [ -f "$file" ] || continue
  # Skip files untouched since the last pass, so a quiet command costs one git call.
  if [ -f "$stamp" ] && [ ! "$file" -nt "$stamp" ]; then
    continue
  fi
  "$ruff" format --quiet "$file" >/dev/null 2>&1
  "$ruff" check --fix --quiet "$file" >/dev/null 2>&1
done
touch "$stamp"
exit 0
