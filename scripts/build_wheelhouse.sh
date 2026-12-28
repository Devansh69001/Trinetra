#!/usr/bin/env bash
#
# Build the offline wheelhouse.
#
# Run this ONCE on a machine with a network. The resulting wheelhouse/ directory
# plus this repository is everything needed to install on an air-gapped machine.
#
# RUN THIS INSIDE WSL, NOT WINDOWS.
# `pip download` fetches wheels for the HOST platform. Running it on Windows
# collects win_amd64 wheels that are useless on the judge's Ubuntu machine.
# Cross-downloading with --platform manylinux2014_x86_64 is possible but
# requires --only-binary=:all: and breaks on any sdist-only package, so
# building on the actual target platform is the reliable path.

set -euo pipefail

cd "$(dirname "$0")/.."

WHEELHOUSE="wheelhouse"
PYTHON="${PYTHON:-python3}"

RED=$'\033[31m'; GREEN=$'\033[32m'; YELLOW=$'\033[33m'; RESET=$'\033[0m'
ok()   { echo "${GREEN}[ ok ]${RESET} $*"; }
info() { echo "${YELLOW}[ .. ]${RESET} $*"; }
die()  { echo "${RED}[fail]${RESET} $*" >&2; exit 1; }

case "$(uname -s)" in
    Linux) ;;
    *) die "must run on Linux (use WSL). Wheels downloaded on $(uname -s) will not install on Ubuntu." ;;
esac

info "python : $($PYTHON --version 2>&1)"
info "target : linux x86_64, cp$($PYTHON -c 'import sys; print(f"{sys.version_info.major}{sys.version_info.minor}")')"

rm -rf "$WHEELHOUSE"
mkdir -p "$WHEELHOUSE"

# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# runtime dependencies
#
# There is no special-casing here any more. torch used to need its own pass
# against the CPU index, because the PyPI wheel drags in ~2 GB of CUDA runtime
# this project never uses -- but torch is no longer a dependency at all (see
# requirements.txt). The remaining CUDA risk is xgboost, and that is handled by
# pinning xgboost-cpu, not by anything this script does.
# ---------------------------------------------------------------------------
info "downloading runtime dependencies"
$PYTHON -m pip download --dest "$WHEELHOUSE" -r requirements.txt

# Dev tools cost ~30 MB and let `make verify` run on the judge's machine, which
# turns "the tests pass" from a claim into something they can check themselves.
#
# Read from requirements-dev.txt rather than a hardcoded list. The list used to
# be spelled out here as "pytest, pytest-cov, ruff", so when httpx was added to
# requirements-dev.txt -- needed by starlette's TestClient, and imported by no
# source file -- it never reached the wheelhouse. `make verify` would then fail
# every API test on exactly the offline machine the bundle exists to serve.
info "downloading dev dependencies (from requirements-dev.txt)"
$PYTHON -m pip download --dest "$WHEELHOUSE" -r requirements-dev.txt

info "downloading build backend (needed for 'pip install -e .' offline)"
$PYTHON -m pip download --dest "$WHEELHOUSE" "setuptools>=68" wheel pip

# ---------------------------------------------------------------------------
# guard rails
# ---------------------------------------------------------------------------

NVIDIA_COUNT=$(find "$WHEELHOUSE" -name 'nvidia_*' | wc -l)
if [ "$NVIDIA_COUNT" -ne 0 ]; then
    echo "${RED}nvidia wheels found:${RESET}"
    find "$WHEELHOUSE" -name 'nvidia_*' -printf '  %f\n'
    die "$NVIDIA_COUNT nvidia-* wheels present -- something re-resolved to a CUDA build. Check that xgboost-cpu, not xgboost, is what got pinned."
fi
ok "no nvidia-* wheels"

# This guard has already earned its keep once: it is what caught
# xgboost==2.1.3 declaring nvidia-nccl-cu12 (342 MB) for multi-GPU training.
# Keep it even though the obvious CUDA offender, torch, is gone -- the next
# one will not announce itself either.
if ! find "$WHEELHOUSE" -name 'xgboost*' | grep -q .; then
    die "no xgboost wheel in the wheelhouse"
fi
ok "xgboost wheel: $(find "$WHEELHOUSE" -name 'xgboost*' -printf '%f\n' | head -1)"

if find "$WHEELHOUSE" -name '*win_amd64*' | grep -q .; then
    die "Windows wheels found -- this was not run on Linux"
fi

# A checksum manifest so the release tarball can be verified after transfer.
info "writing checksums"
( cd "$WHEELHOUSE" && sha256sum ./*.whl ./*.tar.gz 2>/dev/null | sort -k2 > SHA256SUMS ) || true

COUNT=$(find "$WHEELHOUSE" -name '*.whl' | wc -l)
SIZE=$(du -sh "$WHEELHOUSE" | cut -f1)

cat <<SUMMARY

$(ok "wheelhouse built")
    packages : $COUNT wheels
    size     : $SIZE
    location : $(pwd)/$WHEELHOUSE

Verify the offline path actually works before relying on it:

    $PYTHON -m venv /tmp/offline-test
    /tmp/offline-test/bin/pip install --no-index --find-links=$WHEELHOUSE -r requirements.txt

If that succeeds with the network disabled, the bundle is good.
SUMMARY
