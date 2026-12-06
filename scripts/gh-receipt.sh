set -euo pipefail

usage() {
  cat <<'USAGE'
Usage:
  scripts/gh-receipt.sh --repo OWNER/REPO --issue NUMBER --role ROLE --who TEXT \
    --base TEXT --result TEXT --did TEXT --checks TEXT --state TEXT \
    [--unknown TEXT] [--limits TEXT]

ROLE: planner | worker | verifier | orchestrator | human
STATE: implemented=VALUE verified=VALUE published=VALUE deployed=VALUE
VALUE: yes | no | failed | unknown | n/a

The script only appends a comment. It does not validate human grants or change
GitHub Projects status.
USAGE
}

repo="" issue="" role="" who="" base="" result="" did="" checks=""
state="" unknown="Not measured." limits="None recorded."

while (($#)); do
  case "$1" in
    --repo|--issue|--role|--who|--base|--result|--did|--checks|--state|--unknown|--limits)
      if (($# < 2)); then echo "Missing value for $1" >&2; usage >&2; exit 2; fi
      key="$1"; value="$2"; shift 2
      case "$key" in
        --repo) repo="$value" ;;
        --issue) issue="$value" ;;
        --role) role="$value" ;;
        --who) who="$value" ;;
        --base) base="$value" ;;
        --result) result="$value" ;;
        --did) did="$value" ;;
        --checks) checks="$value" ;;
        --state) state="$value" ;;
        --unknown) unknown="$value" ;;
        --limits) limits="$value" ;;
      esac
      ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

for name in repo issue role who base result did checks state; do
  if [[ -z "${!name}" ]]; then
    echo "Missing required option: --${name}" >&2
    usage >&2
    exit 2
  fi
done

if [[ ! "$repo" =~ ^[^/[:space:]]+/[^/[:space:]]+$ ]]; then
  echo "--repo must be OWNER/REPO" >&2; exit 2
fi
if [[ ! "$issue" =~ ^[0-9]+$ ]]; then
  echo "--issue must be a numeric issue number" >&2; exit 2
fi
case "$role" in planner|worker|verifier|orchestrator|human) ;; *)
  echo "Invalid --role: $role" >&2; exit 2 ;;
esac

# Validate the state tokens without changing their supplied order or text.
for key in implemented verified published deployed; do
  if [[ ! " $state " =~ (^|[[:space:]])${key}=(yes|no|failed|unknown|n/a)([[:space:]]|$) ]]; then
    echo "--state must include ${key}=yes|no|failed|unknown|n/a" >&2
    exit 2
  fi
done

if ! command -v gh >/dev/null 2>&1; then
  echo "GitHub CLI (gh) is required." >&2; exit 127
fi

receipt=$(cat <<EOF_RECEIPT
### Receipt — ${role} — $(date -u +%Y-%m-%d)
- Who: ${who}
- Base: ${base}   Result: ${result}
- Did: ${did}
- Checks: ${checks}
- State: ${state}
- Unknown: ${unknown}
- Limits and follow-ups: ${limits}
EOF_RECEIPT
)

gh issue comment "$issue" --repo "$repo" --body "$receipt"