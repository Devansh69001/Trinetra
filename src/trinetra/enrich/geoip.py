"""Offline GeoIP enrichment.

Reads the bundled ``.mmdb`` files with ``geoip2``. No network call is made at
any point -- the databases are files on disk, which is what makes the geo and
ASN features usable in an air-gapped environment.

Enrichment is keyed by IP rather than denormalized onto every observation. A
busy relay appears in tens of thousands of rows but needs exactly one lookup,
so the work is proportional to distinct peers rather than to capture size.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pyarrow as pa

from trinetra.config import GEOIP_ASN_DB, GEOIP_CITY_DB
from trinetra.store.duckdb_store import Store

#: ASN organisations treated as anonymising infrastructure.
#:
#: A modelled *feature*, never a verdict. Plenty of legitimate traffic
#: originates from hosting providers, and the write-up says so: this flag raises
#: a score, it does not decide one.
_ANONYMISER_HINTS = (
    "digitalocean", "amazon", "aws", "hetzner", "m247", "datacamp", "cdn77",
    "contabo", "flokinet", "nforce", "worldstream", "tor", "vpn", "ovh",
    "linode", "vultr", "choopa", "leaseweb", "hostwinds", "privatelayer",
)


def looks_like_anonymiser(org: str | None) -> bool:
    if not org:
        return False
    lowered = org.lower()
    return any(hint in lowered for hint in _ANONYMISER_HINTS)


@dataclass
class EnrichStats:
    distinct_ips: int = 0
    resolved_country: int = 0
    resolved_asn: int = 0
    anonymiser: int = 0
    countries: int = 0

    @property
    def country_rate(self) -> float:
        return self.resolved_country / self.distinct_ips if self.distinct_ips else 0.0

    @property
    def asn_rate(self) -> float:
        return self.resolved_asn / self.distinct_ips if self.distinct_ips else 0.0


def _db_version(path: Path) -> str:
    """Identify the database build behind a lookup.

    Recorded per row because a bundled GeoIP database is a dated snapshot.
    Attribution is accurate as of that build and no later, and the write-up has
    to be able to say which one produced a given claim.
    """
    try:
        import maxminddb

        with maxminddb.open_database(str(path)) as reader:
            meta = reader.metadata()
            built = datetime.fromtimestamp(meta.build_epoch, tz=UTC).strftime("%Y-%m-%d")
            return f"{meta.database_type}@{built}"
    except Exception:  # noqa: BLE001 - provenance is best-effort, not critical
        return path.name


def enrich(store: Store, *, dry_run: bool = False) -> EnrichStats:
    """Resolve every distinct source IP to country, city, coordinates and ASN."""
    import geoip2.database
    import geoip2.errors

    if not GEOIP_CITY_DB.is_file() or not GEOIP_ASN_DB.is_file():
        raise FileNotFoundError(
            f"GeoIP databases missing. See {GEOIP_CITY_DB.parent / 'MANIFEST.txt'} "
            f"or run scripts/fetch_geoip.sh"
        )

    ips = [
        row[0]
        for row in store.con.execute(
            # Both ends. dst_ip was never enriched, so any destination-side
            # feature that needed an ASN read as zero for every entity.
            "SELECT ip FROM ("
            "  SELECT DISTINCT src_ip AS ip FROM observations "
            "  UNION SELECT DISTINCT dst_ip AS ip FROM observations"
            ") WHERE ip NOT IN (SELECT ip FROM ip_geo)"
        ).fetchall()
    ]

    stats = EnrichStats(distinct_ips=len(ips))
    if not ips:
        return stats

    version = f"{_db_version(GEOIP_CITY_DB)}|{_db_version(GEOIP_ASN_DB)}"
    now = datetime.now(UTC)
    resolved: list[tuple] = []
    countries: set[str] = set()

    with (
        geoip2.database.Reader(str(GEOIP_CITY_DB)) as city_db,
        geoip2.database.Reader(str(GEOIP_ASN_DB)) as asn_db,
    ):
        for ip in ips:
            country = city = None
            lat = lon = None
            asn = org = None

            try:
                c = city_db.city(ip)
                country = c.country.iso_code
                city = c.city.name
                lat, lon = c.location.latitude, c.location.longitude
            except (geoip2.errors.AddressNotFoundError, ValueError):
                # Unallocated or reserved space. Recorded as unresolved rather
                # than dropped, so coverage is measurable.
                pass

            try:
                a = asn_db.asn(ip)
                asn = a.autonomous_system_number
                org = a.autonomous_system_organization
            except (geoip2.errors.AddressNotFoundError, ValueError):
                pass

            if country:
                stats.resolved_country += 1
                countries.add(country)
            if asn:
                stats.resolved_asn += 1
            is_anon = looks_like_anonymiser(org)
            if is_anon:
                stats.anonymiser += 1

            resolved.append((ip, country, city, lat, lon, asn, org, is_anon, version, now))

    stats.countries = len(countries)

    if dry_run:
        return stats

    table = pa.table(
        {
            "ip": pa.array([r[0] for r in resolved], pa.string()),
            "country": pa.array([r[1] for r in resolved], pa.string()),
            "city": pa.array([r[2] for r in resolved], pa.string()),
            "lat": pa.array([r[3] for r in resolved], pa.float64()),
            "lon": pa.array([r[4] for r in resolved], pa.float64()),
            "asn": pa.array([r[5] for r in resolved], pa.int32()),
            "asn_org": pa.array([r[6] for r in resolved], pa.string()),
            "is_anonymizer": pa.array([r[7] for r in resolved], pa.bool_()),
            "geoip_db_version": pa.array([r[8] for r in resolved], pa.string()),
            "resolved_at": pa.array([r[9] for r in resolved], pa.timestamp("us", tz="UTC")),
        }
    )

    with store.transaction() as con:
        con.register("_batch_geo", table)
        con.execute(
            "INSERT INTO ip_geo (ip, country, city, lat, lon, asn, asn_org, is_anonymizer, "
            "geoip_db_version, resolved_at) SELECT * FROM _batch_geo "
            "ON CONFLICT (ip) DO NOTHING"
        )
    store.con.unregister("_batch_geo")

    store.audit(
        "cli", "enrich", target="ip_geo",
        distinct_ips=stats.distinct_ips,
        resolved_country=stats.resolved_country,
        resolved_asn=stats.resolved_asn,
        geoip_db_version=version,
    )
    return stats
