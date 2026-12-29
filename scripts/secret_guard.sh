#!/usr/bin/env bash
# J4M pre-commit secret guard.
#
# Design rule (question 6): no key, no token, no live address ever enters
# this repository. This script scans every staged file and blocks the
# commit if it finds:
#   - a private-key block
#   - an AWS-style access key id
#   - a secret-looking assignment (secret/password/api_key/token/... =
#     "....")
#   - an IPv4 address literal (loopback/unspecified are allowed: they are
#     not live addresses, just local test plumbing)
#   - a LITERAL secret value read from a local untracked env file
#     (any *.env in the working tree — they are gitignored, so they
#     exist only on this machine): if a value belonging to a
#     *TOKEN*/*SECRET*/*PASSWORD*/*PASS*/*KEY* variable appears in a
#     staged file, the commit is blocked. Values are never printed;
#     the block names only the staged file. This is the net that
#     catches a real credential — e.g. the eye token — pasted into
#     source, where no pattern would recognise it.
#
# Install: cp scripts/secret_guard.sh .git/hooks/pre-commit
set -u

fail=0

note() { echo "secret-guard: BLOCKED - $1" >&2; fail=1; }

# Collect literal secret values from local env files.
values_file=$(mktemp)
trap 'rm -f "$values_file"' EXIT
while IFS= read -r envf; do
    while IFS='=' read -r k v; do
        case "$k" in
            *TOKEN*|*SECRET*|*PASSWORD*|*PASS*|*KEY*)
                v="${v%\"}"; v="${v#\"}"
                v="${v%\'}"; v="${v#\'}"
                if [ "${#v}" -ge 12 ]; then
                    printf '%s\n' "$v" >> "$values_file"
                fi
                ;;
        esac
    done < "$envf"
done <<EOF_ENVLIST
$(find . -name '*.env' -not -path './.git/*' 2>/dev/null)
EOF_ENVLIST

# The guard scans itself for its own pattern strings otherwise.
SELF="scripts/secret_guard.sh"

files=$(git diff --cached --name-only --diff-filter=ACM)
[ -z "$files" ] && exit 0

for f in $files; do
    [ "$f" = "$SELF" ] && continue
    content=$(git show ":$f" 2>/dev/null) || continue
    [ -z "$content" ] && continue

    if printf '%s' "$content" | grep -Eq -- '-----BEGIN [A-Z ]*PRIVATE KEY-----'; then
        note "$f contains a private-key block"
    fi

    if printf '%s' "$content" | grep -Eq 'AKIA[0-9A-Z]{16}'; then
        note "$f contains an AWS-style access key id"
    fi

    if printf '%s' "$content" | grep -Eiq "(secret|passwd|password|api_key|apikey|private_key|token)[\"']?[[:space:]]*[:=][[:space:]]*[\"'][^\"']{12,}[\"']"; then
        note "$f contains a secret-looking assignment"
    fi

    if [ -s "$values_file" ] \
            && printf '%s' "$content" | grep -Fq -f "$values_file"; then
        note "$f contains a literal secret value from a local env file"
    fi

    ips=$(printf '%s' "$content" | grep -Eo '\b([0-9]{1,3}\.){3}[0-9]{1,3}\b' | sort -u || true)
    for ip in $ips; do
        case "$ip" in
            127.0.0.1|0.0.0.0) ;;  # local plumbing, not a live address
            *) note "$f contains IPv4 literal $ip" ;;
        esac
    done
done

if [ "$fail" -ne 0 ]; then
    echo "secret-guard: commit rejected. Secrets and live addresses stay out of this repo." >&2
    exit 1
fi
exit 0
