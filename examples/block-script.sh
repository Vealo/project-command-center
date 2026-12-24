#!/usr/bin/env bash
# Example dashboard script block for Project Command Center.
#
# The plugin runs a declared script block with cwd = the project folder and argv only
# (no shell), then reads one JSON envelope from stdout (docs/dashboard-spec.md §3).
# Log lines before the envelope are ignored; the envelope itself must be ≤ 256 KiB.
#
# Modes:
#   --metrics  counts from git + docs/plans/imp/*.md frontmatter (kind = metrics)
#   --table    table of docs/plans/imp/*.md frontmatter (kind = table)
#   --backlog  table of rows from docs/plans/BACKLOG.md (kind = table, if present)
#
# Usage in .hermes/dashboard.toml (after copying this file into the project, e.g. as
# scripts/block-script.sh and chmod +x):
#   command = ["scripts/block-script.sh", "--metrics"]
#   command = ["scripts/block-script.sh", "--table"]
#   command = ["scripts/block-script.sh", "--backlog"]
set -euo pipefail

mode="${1:---metrics}"
now="$(date +%Y-%m-%dT%H:%M:%S%:z)"

# Print one JSON string without quotes, backslashes and newlines.
clean() {
  tr -d '\n"\\' | tr '\t' ' '
}

trim() {
  local value="$1"
  value="${value#"${value%%[![:space:]]*}"}"
  value="${value%"${value##*[![:space:]]}"}"
  printf '%s' "$value"
}

if [[ "$mode" == "--metrics" ]]; then
  head_short="$(git rev-parse --short HEAD 2>/dev/null || echo "no-git")"
  tracked="$(git ls-files 2>/dev/null | wc -l | tr -d ' ')"

  plans=0
  closed=0
  if [[ -d docs/plans/imp ]]; then
    for file in docs/plans/imp/*.md; do
      [[ -e "$file" ]] || continue
      plans=$((plans + 1))
      finalization="$(awk -F': *' '/^finalization_status:/ {print $2; exit}' "$file" | tr -d '"' | clean || true)"
      if [[ "$finalization" == "closed" ]]; then
        closed=$((closed + 1))
      fi
    done
  fi
  open=$((plans - closed))

  printf '{"v":1,"title":"Repo metrics","kind":"metrics","data":{"items":['
  printf '{"label":"HEAD","value":"%s","tone":"%s"},' "$head_short" "$( [[ "$head_short" == "no-git" ]] && echo neutral || echo ok )"
  printf '{"label":"Tracked files","value":"%s","tone":"neutral"},' "$tracked"
  printf '{"label":"IMP plans","value":"%s","tone":"neutral"},' "$plans"
  printf '{"label":"IMP closed","value":"%s","tone":"ok"},' "$closed"
  printf '{"label":"IMP open","value":"%s","tone":"%s"}' "$open" "$( (( open > 0 )) && echo warn || echo ok )"
  printf ']},"updated_at":"%s","source_url":"docs/plans/imp"}\n' "$now"
  exit 0
fi

if [[ "$mode" == "--table" ]]; then
  printf '{"v":1,"title":"IMP plans","kind":"table","data":{"columns":["IMP","Status","Progress","Finalization"],"rows":['
  first=1
  if [[ -d docs/plans/imp ]]; then
    for file in docs/plans/imp/*.md; do
      [[ -e "$file" ]] || continue
      name="$(basename "$file" .md | clean)"
      status="$(awk -F': *' '/^status:/ {print $2; exit}' "$file" | tr -d '"' | clean || true)"
      progress="$(awk -F': *' '/^progress:/ {print $2; exit}' "$file" | tr -d '"' | clean || true)"
      finalization="$(awk -F': *' '/^finalization_status:/ {print $2; exit}' "$file" | tr -d '"' | clean || true)"
      [[ -n "$status" ]] || status="unknown"
      [[ -n "$progress" ]] || progress="—"
      [[ -n "$finalization" ]] || finalization="—"
      if (( first == 1 )); then first=0; else printf ','; fi
      printf '["%s","%s","%s","%s"]' "$name" "$status" "$progress" "$finalization"
    done
  fi
  printf '],"empty":"No docs/plans/imp/*.md in this project"},"updated_at":"%s","source_url":"docs/plans/imp"}\n' "$now"
  exit 0
fi

if [[ "$mode" == "--backlog" ]]; then
  printf '{"v":1,"title":"Backlog","kind":"table","data":{"columns":["ID","Section","Problem"],"rows":['
  first=1
  section=""
  if [[ -f docs/plans/BACKLOG.md ]]; then
    while IFS= read -r line; do
      line="${line%$'\r'}"
      if [[ "$line" == "## "* ]]; then
        section="${line#\#\# }"
        continue
      fi
      [[ "$line" =~ ^\|\ \`BL-[0-9]+\`\ \| ]] || continue
      IFS='|' read -r -a parts <<< "$line"
      id="${parts[1]:-}"
      problem="${parts[2]:-}"
      id="$(trim "$(printf '%s' "$id" | tr -d '`' | clean)")"
      problem="$(trim "$(printf '%s' "$problem" | clean)")"
      section_clean="$(trim "$(printf '%s' "$section" | clean)")"
      if (( first == 1 )); then first=0; else printf ','; fi
      printf '["%s","%s","%s"]' "$id" "$section_clean" "$problem"
    done < docs/plans/BACKLOG.md
  fi
  printf '],"empty":"No BL-* rows in docs/plans/BACKLOG.md"},"updated_at":"%s","source_url":"docs/plans/BACKLOG.md"}\n' "$now"
  exit 0
fi

echo "unknown mode: $mode (expected --metrics, --table or --backlog)" >&2
exit 2
