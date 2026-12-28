"""Entity behaviour profiles.

The generator is an agent-based simulation, not a random-row emitter. Each
entity belongs to a profile that governs how much it moves, to how many
counterparties, how often it reuses addresses, what it pays in fees, and when in
the day it is active.

That matters because the detector has to learn a *behavioural* signature. If
benign traffic were uniform noise, any anomaly detector would score perfectly
and the evaluation would be meaningless. Realistic heterogeneity among benign
entities is what makes the problem non-trivial -- and several benign profiles
here (exchange, mixer, mining pool) deliberately exhibit traits that superficially
resemble the illicit typologies, so the model cannot separate them on volume or
fan-out alone.
"""

from __future__ import annotations

import random
import string
from dataclasses import dataclass, field
from enum import Enum

# Bech32 excludes 1, b, i and o to avoid transcription ambiguity.
_BECH32_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_BASE58_CHARSET = "".join(
    c for c in string.digits + string.ascii_letters if c not in "0OIl"
)


class Profile(str, Enum):
    RETAIL = "retail"
    MERCHANT = "merchant"
    EXCHANGE = "exchange"
    MINING_POOL = "mining_pool"
    MIXER = "mixer"
    DARKNET_MARKET = "darknet_market"
    RANSOMWARE = "ransomware"
    MULE = "mule"


@dataclass(frozen=True)
class ProfileSpec:
    """Behavioural parameters for one profile."""

    #: Relative share of the entity population.
    weight: float
    #: Log-normal parameters for payment size in BTC (mu, sigma on log scale).
    amount_mu: float
    amount_sigma: float
    #: Transactions per day, mean of a Poisson draw.
    tx_per_day: float
    #: Typical number of outputs, excluding change.
    out_min: int
    out_max: int
    #: Probability an address is reused rather than freshly derived.
    #: Benign profiles reuse substantially, as real wallets do. The illicit
    #: profiles deliberately do not: a fresh address per payment is part of
    #: the behaviour being modelled, and it is also what makes them harder to
    #: cluster -- which is realistic rather than convenient.
    address_reuse: float
    #: Fee as a fraction of the transaction value, before jitter.
    fee_rate: float
    #: Number of node IPs the entity broadcasts from.
    ip_count_min: int = 1
    ip_count_max: int = 2
    #: Peak activity hour (UTC) and spread, giving each profile a diurnal shape.
    peak_hour: int = 14
    hour_spread: float = 5.0
    #: Fraction of this profile's IPs drawn from anonymiser ASNs.
    anonymiser_bias: float = 0.02
    #: Probability the entity routes every announcement through one dedicated
    #: relay node rather than its public peer set. High for operators who run
    #: infrastructure -- exchanges, pools -- and for actors with operational
    #: discipline. Deliberately not exclusive to illicit profiles, so
    #: destination concentration is a signal that interacts rather than a
    #: giveaway that classifies.
    private_relay: float = 0.03
    #: Preferred script types, sampled uniformly.
    scripts: tuple[str, ...] = ("p2wpkh", "p2pkh", "p2sh")


#: Tuned so benign traffic spans several orders of magnitude in volume and
#: fan-out. An exchange looks superficially like a layering hub; a mining pool
#: looks like a fan-out; a mixer looks like a mixer. Separating the illicit ones
#: has to rest on more than a single feature.
PROFILES: dict[Profile, ProfileSpec] = {
    Profile.RETAIL: ProfileSpec(
        weight=0.55, amount_mu=-3.2, amount_sigma=1.1, tx_per_day=0.35,
        out_min=1, out_max=2, address_reuse=0.55, fee_rate=0.0016,
        peak_hour=19, hour_spread=4.5, scripts=("p2wpkh", "p2pkh"),
    ),
    Profile.MERCHANT: ProfileSpec(
        weight=0.16, amount_mu=-2.4, amount_sigma=0.9, tx_per_day=3.0,
        out_min=1, out_max=3, address_reuse=0.72, fee_rate=0.0011,
        peak_hour=13, hour_spread=4.0, scripts=("p2wpkh", "p2sh"),
    ),
    Profile.EXCHANGE: ProfileSpec(
        weight=0.05, amount_mu=-0.6, amount_sigma=1.5, tx_per_day=42.0,
        out_min=3, out_max=8, address_reuse=0.80, fee_rate=0.0006,
        ip_count_min=3, ip_count_max=6, peak_hour=12, hour_spread=7.5, private_relay=0.75,
        scripts=("p2wpkh", "p2sh", "p2wsh"),
    ),
    Profile.MINING_POOL: ProfileSpec(
        weight=0.02, amount_mu=0.5, amount_sigma=0.7, tx_per_day=9.0,
        out_min=6, out_max=14, address_reuse=0.55, fee_rate=0.0004,
        ip_count_min=2, ip_count_max=4, peak_hour=10, hour_spread=8.0, private_relay=0.85,
        scripts=("p2wpkh",),
    ),
    Profile.MIXER: ProfileSpec(
        weight=0.03, amount_mu=-1.6, amount_sigma=0.35, tx_per_day=16.0,
        out_min=4, out_max=8, address_reuse=0.05, fee_rate=0.0022,
        ip_count_min=2, ip_count_max=5, peak_hour=2, hour_spread=8.0, private_relay=0.65,
        anonymiser_bias=0.55, scripts=("p2wpkh", "p2tr"),
    ),
    Profile.DARKNET_MARKET: ProfileSpec(
        weight=0.03, amount_mu=-2.6, amount_sigma=1.0, tx_per_day=13.0,
        out_min=2, out_max=5, address_reuse=0.12, fee_rate=0.0019,
        ip_count_min=2, ip_count_max=4, peak_hour=1, hour_spread=6.5, private_relay=0.55,
        anonymiser_bias=0.62, scripts=("p2wpkh", "p2tr", "p2wsh"),
    ),
    Profile.RANSOMWARE: ProfileSpec(
        weight=0.02, amount_mu=-1.3, amount_sigma=0.8, tx_per_day=2.2,
        out_min=1, out_max=3, address_reuse=0.06, fee_rate=0.0028,
        ip_count_min=1, ip_count_max=3, peak_hour=3, hour_spread=7.0,
        anonymiser_bias=0.70, scripts=("p2wpkh", "p2tr"),
    ),
    Profile.MULE: ProfileSpec(
        weight=0.14, amount_mu=-2.1, amount_sigma=0.85, tx_per_day=1.6,
        out_min=1, out_max=3, address_reuse=0.40, fee_rate=0.0018,
        peak_hour=8, hour_spread=6.0, anonymiser_bias=0.22,
        scripts=("p2wpkh", "p2pkh"),
    ),
}


def make_address(rng: random.Random, script_type: str) -> str:
    """Generate a syntactically plausible address for a script type.

    Not cryptographically derived -- these are synthetic identifiers. The
    prefixes and charsets are correct so the data looks right in a dashboard and
    so any downstream code that inspects an address prefix behaves as it would
    on real data.
    """
    if script_type == "p2pkh":
        return "1" + "".join(rng.choice(_BASE58_CHARSET) for _ in range(33))
    if script_type == "p2sh":
        return "3" + "".join(rng.choice(_BASE58_CHARSET) for _ in range(33))
    if script_type == "p2tr":
        return "bc1p" + "".join(rng.choice(_BECH32_CHARSET) for _ in range(58))
    if script_type == "p2wsh":
        return "bc1q" + "".join(rng.choice(_BECH32_CHARSET) for _ in range(58))
    return "bc1q" + "".join(rng.choice(_BECH32_CHARSET) for _ in range(38))


def make_txid(rng: random.Random) -> str:
    return "".join(rng.choice("0123456789abcdef") for _ in range(64))


@dataclass
class Entity:
    """One simulated actor: a wallet cluster plus the nodes it broadcasts from."""

    entity_id: str
    profile: Profile
    spec: ProfileSpec
    addresses: list[str] = field(default_factory=list)
    ips: list[str] = field(default_factory=list)
    #: Addresses this entity has received to and not yet spent -- its UTXO
    #: pool. Spending from it is what makes common-input-ownership work: real
    #: wallets co-spend previously received outputs, and that co-spending is the
    #: only signal CIOH has. Without a pool, every input is a fresh address, no
    #: two addresses ever co-occur, and clustering degenerates to one entity per
    #: address.
    received: list[str] = field(default_factory=list)
    #: Ground-truth typology label; "benign" unless a typology is injected.
    label: str = "benign"
    #: Transactions this entity has originated, for reporting.
    tx_count: int = 0

    def address(self, rng: random.Random) -> str:
        """Return an address, reusing an existing one per the profile's rate."""
        if self.addresses and rng.random() < self.spec.address_reuse:
            return rng.choice(self.addresses)
        script = rng.choice(self.spec.scripts)
        addr = make_address(rng, script)
        self.addresses.append(addr)
        return addr

    def receive(self, rng: random.Random, *, fresh: bool = False) -> str:
        """Return an address to be paid to, and remember it as spendable."""
        addr = self.fresh_address(rng) if fresh else self.address(rng)
        self.received.append(addr)
        return addr

    def spend_inputs(self, rng: random.Random, n: int) -> list[str]:
        """Pick ``n`` input addresses, preferring previously received outputs.

        The occasional fallback to a brand-new address models a wallet spending
        a UTXO the capture never observed being received -- partial visibility
        is normal, and it keeps clustering from being trivially perfect.
        """
        out: list[str] = []
        for _ in range(n):
            if self.received and rng.random() < 0.88:
                out.append(self.received.pop(rng.randrange(len(self.received))))
            else:
                out.append(self.address(rng))
        return out

    def spend_exactly(self, addresses: list[str]) -> list[str]:
        """Spend these specific received outputs, and no others.

        spend_inputs picks from the whole wallet, which is right for ordinary
        spending and wrong for a typology whose signature *is* which coins get
        spent together: a ransomware consolidation spends the victims' payments.
        """
        for addr in addresses:
            if addr in self.received:
                self.received.remove(addr)
        return list(addresses)

    def fresh_address(self, rng: random.Random) -> str:
        """Always derive a new address, regardless of the reuse rate.

        Used by typologies where never reusing an address is part of the
        signature being modelled.
        """
        addr = make_address(rng, rng.choice(self.spec.scripts))
        self.addresses.append(addr)
        return addr


def build_population(rng: random.Random, count: int) -> list[Entity]:
    """Create the entity population with profiles sampled by weight."""
    kinds = list(PROFILES)
    weights = [PROFILES[k].weight for k in kinds]

    entities: list[Entity] = []
    for i in range(count):
        profile = rng.choices(kinds, weights=weights, k=1)[0]
        spec = PROFILES[profile]
        entity = Entity(entity_id=f"E{i:06d}", profile=profile, spec=spec)
        # Seed each entity with a few addresses so the first transactions have
        # something to reuse and the reuse rate is meaningful from the start.
        for _ in range(rng.randint(1, 4)):
            entity.address(rng)
        entities.append(entity)
    return entities
