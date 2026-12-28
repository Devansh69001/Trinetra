#!/usr/bin/env bash
#
# Download the offline GeoIP databases (DB-IP Lite: City + ASN).
#
# Run this ONCE, from WSL, while you still have a network. The resulting .mmdb
# files are what every geo and ASN feature reads at runtime; nothing is ever
# fetched while the pipeline runs.
#
# Licence: CC BY 4.0. Attribution to DB-IP is a CONDITION OF USE, not a
# courtesy -- it must appear in the dashboard footer and in docs/writeup.md.
#
# Usage:
#   ./scripts/fetch_geoip.sh           # skip files that already exist
#   ./scripts/fetch_geoip.sh --force   # re-download regardless

set -euo pipefail

cd "$(dirname "$0")/.."

GEOIP_DIR="data/geoip"
MANIFEST="$GEOIP_DIR/MANIFEST.txt"
BASE_URL="https://download.db-ip.com/free"
FORCE=0
[ "${1:-}" = "--force" ] && FORCE=1

RED=$'\033[31m'; GREEN=$'\033[32m'; YELLOW=$'\033[33m'; RESET=$'\033[0m'
ok()   { echo "${GREEN}[ ok ]${RESET} $*"; }
info() { echo "${YELLOW}[ .. ]${RESET} $*"; }
die()  { echo "${RED}[fail]${RESET} $*" >&2; exit 1; }

command -v curl >/dev/null 2>&1 || die "curl is required (apt install curl)"
command -v gunzip >/dev/null 2>&1 || die "gunzip is required (apt install gzip)"

mkdir -p "$GEOIP_DIR"

# DB-IP publishes a new build monthly, and the URL carries the month. The new
# build does not always land on the 1st, so a script that only ever tries the
# current month is broken for several days each month. Try current, then fall
# back to the previous one.
MONTH_NOW=$(date -u +%Y-%m)
MONTH_PREV=$(date -u -d "$(date -u +%Y-%m-01) -1 month" +%Y-%m)

# resolve_month <dataset> -> echoes the month whose build actually exists
resolve_month() {
    local dataset="$1"
    for month in "$MONTH_NOW" "$MONTH_PREV"; do
        if curl -sfI --max-time 30 "$BASE_URL/dbip-${dataset}-lite-${month}.mmdb.gz" >/dev/null 2>&1; then
            echo "$month"
            return 0
        fi
    done
    return 1
}

# fetch <dataset> <target-filename>
fetch() {
    local dataset="$1" target="$2"
    local dest="$GEOIP_DIR/$target"

    if [ -f "$dest" ] && [ "$FORCE" -eq 0 ]; then
        ok "$target already present ($(du -h "$dest" | cut -f1)) -- use --force to re-download"
        return 0
    fi

    local month
    month=$(resolve_month "$dataset") \
        || die "no published build found for '$dataset' in $MONTH_NOW or $MONTH_PREV (network down, or DB-IP changed their URL scheme)"

    local url="$BASE_URL/dbip-${dataset}-lite-${month}.mmdb.gz"
    info "downloading $dataset ($month)"
    echo "       $url"

    # Download to a temp name so an interrupted transfer can never be mistaken
    # for a complete database on the next run.
    curl -L --fail --progress-bar --max-time 1800 -o "$dest.gz.part" "$url" \
        || die "download failed: $url"
    mv "$dest.gz.part" "$dest.gz"

    info "decompressing to $target"
    gunzip -f "$dest.gz"

    # Record the vintage. The write-up has to be able to state which build
    # produced a given geo claim rather than implying live accuracy.
    {
        echo ""
        echo "# fetched $(date -u +%Y-%m-%dT%H:%M:%SZ)  release=$month  source=$url"
        sha256sum "$dest"
    } >> "$MANIFEST"

    ok "$target  $(du -h "$dest" | cut -f1)  (release $month)"
}

echo "DB-IP Lite GeoIP fetch"
echo "======================"

fetch city "dbip-city-lite.mmdb"
fetch asn  "dbip-asn-lite.mmdb"

# ---------------------------------------------------------------------------
# Self-test.
#
# A truncated or HTML-error-page download still leaves a plausible-looking file
# on disk. Without this check the failure surfaces much later as silently null
# geo columns, which is far more expensive to diagnose.
# ---------------------------------------------------------------------------

PY=""
for candidate in .venv-linux/bin/python .venv/bin/python python3; do
    if [ -x "$candidate" ] || command -v "$candidate" >/dev/null 2>&1; then
        if "$candidate" -c 'import geoip2' 2>/dev/null; then
            PY="$candidate"
            break
        fi
    fi
done

if [ -z "$PY" ]; then
    info "skipping self-test: geoip2 is not installed in any interpreter yet"
    info "re-run this script after 'make setup' to verify the databases open"
    exit 0
fi

info "verifying databases open and resolve a known address"
"$PY" - <<'PYTEST'
import sys
from pathlib import Path

import geoip2.database

TEST_IP = "8.8.8.8"  # Google Public DNS, AS15169 -- stable and unambiguous
failures = []

try:
    with geoip2.database.Reader("data/geoip/dbip-city-lite.mmdb") as r:
        city = r.city(TEST_IP)
        country = city.country.iso_code
        lat, lon = city.location.latitude, city.location.longitude
        print(f"       city db : {TEST_IP} -> country={country} lat={lat} lon={lon}")
        if not country:
            failures.append("city database returned no country")
        if lat is None or lon is None:
            failures.append("city database returned no coordinates (wrong dataset?)")
except Exception as exc:
    failures.append(f"city database unreadable: {exc}")

try:
    with geoip2.database.Reader("data/geoip/dbip-asn-lite.mmdb") as r:
        asn = r.asn(TEST_IP)
        print(f"       asn db  : {TEST_IP} -> AS{asn.autonomous_system_number} "
              f"({asn.autonomous_system_organization})")
        if not asn.autonomous_system_number:
            failures.append("asn database returned no ASN")
except Exception as exc:
    failures.append(f"asn database unreadable: {exc}")

if failures:
    for f in failures:
        print(f"       FAIL: {f}", file=sys.stderr)
    sys.exit(1)
PYTEST

ok "both databases verified"
echo
echo "Remember: DB-IP is CC BY 4.0 -- attribution is required in the dashboard"
echo "footer and in docs/writeup.md before submission."
