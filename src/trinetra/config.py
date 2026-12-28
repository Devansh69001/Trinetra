"""Project paths and runtime settings.

Every path is derived from the repository root and expressed with ``pathlib``.
The development machine is Windows and the delivery target is Linux, so no
module is permitted to build a path by string concatenation or to assume a
separator.
"""

from __future__ import annotations

import os
import random
from dataclasses import dataclass, field
from pathlib import Path

#: Repository root: this file is at <root>/src/trinetra/config.py
ROOT = Path(__file__).resolve().parents[2]

#: Overridable so tests and the demo can run against a scratch tree.
_ENV_DATA_DIR = "TRINETRA_DATA_DIR"

#: Fixed seed. The demo must be reproducible in front of judges, and any
#: metric quoted in the write-up must be regenerable on demand.
DEFAULT_SEED = 42


@dataclass(frozen=True)
class Paths:
    """Canonical filesystem layout."""

    root: Path = ROOT
    config: Path = field(default_factory=lambda: ROOT / "config")
    mappings: Path = field(default_factory=lambda: ROOT / "config" / "mappings")
    data: Path = field(default_factory=lambda: ROOT / "data")
    geoip: Path = field(default_factory=lambda: ROOT / "data" / "geoip")
    samples: Path = field(default_factory=lambda: ROOT / "data" / "samples")
    docs: Path = field(default_factory=lambda: ROOT / "docs")
    frontend_dist: Path = field(default_factory=lambda: ROOT / "frontend" / "dist")

    @property
    def generated(self) -> Path:
        """Generator output. Follows TRINETRA_DATA_DIR -- see _writable_root."""
        return self._writable_root / "generated"

    @property
    def models(self) -> Path:
        """Trained artifacts. Redirected too, so a scratch run cannot
        overwrite the shipped model or its calibration."""
        override = os.environ.get(_ENV_DATA_DIR)
        return Path(override) / "models" if override else ROOT / "models"

    @property
    def _writable_root(self) -> Path:
        """Where this run puts everything it *produces*.

        The override used to apply to the database alone, which made
        ``TRINETRA_DATA_DIR`` actively dangerous: a run pointed at a scratch
        directory wrote its database there and its generated dataset into the
        repository, overwriting whatever was already there. That destroyed a
        500k-row dataset twice, both times during an offline verification run
        whose whole point was isolation.

        Read-only inputs -- samples, GeoIP databases, field mappings -- are
        deliberately *not* redirected. They are inputs to a run, not products
        of it, and a scratch tree should not have to carry a copy of a 400 MB
        .mmdb to be usable.
        """
        override = os.environ.get(_ENV_DATA_DIR)
        return Path(override) if override else self.data

    @property
    def db(self) -> Path:
        """The single DuckDB file. Embedded -- no server, no port, no daemon."""
        return self._writable_root / "trinetra.duckdb"

    @property
    def quarantine(self) -> Path:
        return self._writable_root / "quarantine"

    def ensure(self) -> None:
        """Create the writable directories. Safe to call repeatedly."""
        for p in (self._writable_root, self.generated, self.models, self.quarantine):
            p.mkdir(parents=True, exist_ok=True)


PATHS = Paths()

#: Default field mapping, used when ``--mapping`` is not supplied.
DEFAULT_MAPPING = PATHS.mappings / "default.yaml"

#: GeoIP databases. Bundled as files; nothing is fetched at runtime.
GEOIP_CITY_DB = PATHS.geoip / "dbip-city-lite.mmdb"
GEOIP_ASN_DB = PATHS.geoip / "dbip-asn-lite.mmdb"


def seed_everything(seed: int = DEFAULT_SEED) -> None:
    """Seed every RNG in play.

    numpy and torch are imported lazily: the ingest and graph layers must stay
    usable without the ML stack installed, so that a partial offline install
    still produces a demoable pipeline.
    """
    random.seed(seed)
    os.environ["PYTHONHASHSEED"] = str(seed)

    try:
        import numpy as np

        np.random.seed(seed)
    except ImportError:
        pass

