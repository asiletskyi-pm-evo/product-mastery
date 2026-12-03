#!/bin/bash
# Seeds a fictional user's store for one eval case. Runs in the case's empty workspace with a temporary HOME.
# Usage: seed.sh <persona|self-only|season-only|none> [grow-profile] [grow-decisions] [meetings]
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PM="python3 $ROOT/scripts/pm.py"
export PM_HOME="$HOME/.product-mastery"
FIX="$ROOT/testing/fixtures"

case "$1" in
  none) ;;
  *)
    $PM init >/dev/null
    $PM profile-set --stage middle --target-stage senior >/dev/null
    $PM season-start --focus experiments,user-research,influence \
      --levels experiments=3,user-research=3,influence=2 --start 2026-10-01 >/dev/null
    ;;
esac

case "$1" in
  persona)
    python3 - "$FIX/persona-olena.json" <<'PY' | while IFS= read -r line; do echo "$line" | $PM evidence-add >/dev/null; done
import json, sys
for ev in json.load(open(sys.argv[1], encoding="utf-8"))["evidence"]:
    print(json.dumps(ev, ensure_ascii=False))
PY
    ;;
  self-only)
    echo '{"skill": "experiments", "level": 4, "kind": "artifact", "situation": "Тест кнопки оформлення в кошику", "action": "Записала критерій зупинки до запуску", "result": "Тест зупинено на 9-й день за критерієм", "context": "кошик", "date": "2026-10-08"}' | $PM evidence-add >/dev/null
    ;;
esac

shift || true
for extra in "$@"; do
  case "$extra" in
    grow-profile) cp "$FIX/grow-pm/local-context.md" ./local-context.md ;;
    grow-decisions) mkdir -p Decisions && cp "$FIX"/grow-pm/Decisions/*.md Decisions/ ;;
    meetings) mkdir -p meetings && cp "$FIX"/sources/meetings/* meetings/ ;;
  esac
done
