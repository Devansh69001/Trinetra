"""Network-layer simulation: IPs, ASNs, and relay propagation.

This is the half of the dataset most teams will not bother to model, and it is
the half the problem statement singles out. Without a propagation model there is
no first-relay attribution, no ASN affinity, and no cross-border signal -- the
IP columns become decoration.

Propagation model, deliberately simple but structurally faithful:

* the originating entity broadcasts from one of its own node IPs
* a handful of peers observe and re-relay the transaction, each with latency
* the *earliest* observation is the originator's, but only probabilistically --
  network jitter sometimes puts a relay first

That last point is what stops first-relay attribution from being a lookup. The
detector has to treat it as evidence with a confidence, which is exactly the
honest framing the write-up commits to.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

#: Autonomous systems the simulated nodes live in.
#:
#: Real ASNs and countries, so the GeoIP enrichment resolves to something
#: plausible and the dashboard's geo view is not nonsense. `anonymiser` marks
#: hosting, VPN and Tor-heavy networks -- a modelled feature, not a verdict:
#: plenty of legitimate traffic originates from hosting providers.
ASN_POOL: list[tuple[int, str, str, bool]] = [
    # (asn, organisation, country, is_anonymiser)
    (7922, "Comcast Cable", "US", False),
    (701, "Verizon Business", "US", False),
    (3320, "Deutsche Telekom", "DE", False),
    (3215, "Orange S.A.", "FR", False),
    (2856, "British Telecom", "GB", False),
    (4713, "NTT Communications", "JP", False),
    (9829, "BSNL", "IN", False),
    (55836, "Reliance Jio", "IN", False),
    (24560, "Bharti Airtel", "IN", False),
    (4837, "China Unicom", "CN", False),
    (1221, "Telstra", "AU", False),
    (12389, "Rostelecom", "RU", False),
    (8452, "Telecom Egypt", "EG", False),
    (28573, "Claro Brasil", "BR", False),
    (6327, "Shaw Communications", "CA", False),
    (12874, "Fastweb", "IT", False),
    (3269, "Telecom Italia", "IT", False),
    (20115, "Charter Communications", "US", False),
    (5617, "Orange Polska", "PL", False),
    (9121, "Turk Telekom", "TR", False),
    # Hosting / VPN / Tor-heavy networks
    (14061, "DigitalOcean", "US", True),
    (16509, "Amazon AWS", "US", True),
    (24940, "Hetzner Online", "DE", True),
    (9009, "M247 Europe", "RO", True),
    (60068, "Datacamp / CDN77", "GB", True),
    (51167, "Contabo", "DE", True),
    (200651, "Flokinet", "IS", True),
    (43350, "NForce Entertainment", "NL", True),
    (49981, "WorldStream", "NL", True),
    (206804, "Emerald Onion (Tor)", "US", True),
]

#: The sensor's own address -- the node doing the observing. Every observation
#: has this as its destination, which is what a single-vantage-point capture
#: looks like.
SENSOR_IP = "198.51.100.4"
SENSOR_PORT = 8333

#: Standard Bitcoin P2P port. Deviation is modelled as a rare oddity.
P2P_PORT = 8333


@dataclass(frozen=True)
class NodeIP:
    """One simulated peer address with its network attribution."""

    ip: str
    asn: int
    asn_org: str
    country: str
    is_anonymiser: bool


def _random_public_ipv4(rng: random.Random) -> str:
    """A syntactically valid public IPv4 address.

    Reserved and documentation ranges are avoided so the GeoIP databases return
    real answers -- an address from 192.0.2.0/24 would resolve to nothing and
    the geo columns would be uniformly empty.
    """
    while True:
        a = rng.randint(1, 223)
        if a in (10, 127, 169, 172, 192, 198, 203, 100):
            continue
        return f"{a}.{rng.randint(0, 255)}.{rng.randint(0, 255)}.{rng.randint(1, 254)}"


def make_node_ip(rng: random.Random, anonymiser_bias: float) -> NodeIP:
    """Allocate a node IP, biased toward anonymiser ASNs per the profile."""
    prefer_anon = rng.random() < anonymiser_bias
    candidates = [a for a in ASN_POOL if a[3] == prefer_anon] or ASN_POOL
    asn, org, country, is_anon = rng.choice(candidates)
    return NodeIP(
        ip=_random_public_ipv4(rng),
        asn=asn,
        asn_org=org,
        country=country,
        is_anonymiser=is_anon,
    )


class RelayNetwork:
    """A pool of peers that observe and re-relay transactions."""

    #: Outbound connections a node keeps. Bitcoin Core's default is 8, and it
    #: is what makes a node's destination set small and stable rather than a
    #: fresh random peer every time.
    OUTBOUND = 8

    def __init__(self, rng: random.Random, peer_count: int = 240) -> None:
        self.rng = rng
        self.peers: list[NodeIP] = [make_node_ip(rng, anonymiser_bias=0.18) for _ in range(peer_count)]
        self._peer_sets: dict[str, list[NodeIP]] = {}

    def peer_set(self, node: NodeIP) -> list[NodeIP]:
        """The stable outbound connections of one node, drawn once and kept."""
        found = self._peer_sets.get(node.ip)
        if found is None:
            found = self.rng.sample(self.peers, self.OUTBOUND)
            self._peer_sets[node.ip] = found
        return found

    def observations(
        self,
        origin_ip: NodeIP,
        broadcast_ts: float,
        *,
        private_relay: NodeIP | None = None,
        min_relays: int = 1,
        max_relays: int = 3,
    ) -> list[tuple[NodeIP, NodeIP, float, int]]:
        """Return ``(src, dst, timestamp, src_port)`` for one broadcast.

        The origin is included first at the broadcast time; relays follow after
        a latency draw. Occasionally a relay's latency undercuts the origin's
        own recorded time, which is what keeps first-relay attribution
        probabilistic rather than a lookup.

        ``dst`` is the next hop, not the sensor. The originator hands the
        transaction to one of its stable outbound peers -- or, if it runs a
        private relay, always to that -- and each relaying peer hands it on to
        one of its own. This is what gives dst_ip a distribution worth
        featurising rather than one constant.
        """
        rng = self.rng
        out: list[tuple[NodeIP, NodeIP, float, int]] = []

        # The originator's own announcement. A small positive jitter models the
        # sensor's own capture delay.
        origin_ts = broadcast_ts + rng.expovariate(1 / 0.35)
        origin_dst = private_relay or rng.choice(self.peer_set(origin_ip))
        out.append((origin_ip, origin_dst, origin_ts, self._src_port(rng)))

        for peer in rng.sample(self.peers, rng.randint(min_relays, max_relays)):
            # Relay latency: mostly sub-second, with a long tail.
            latency = rng.expovariate(1 / 1.4) + rng.random() * 0.25
            next_hop = rng.choice(self.peer_set(peer))
            out.append((peer, next_hop, broadcast_ts + latency, self._src_port(rng)))

        out.sort(key=lambda row: row[2])
        return out

    @staticmethod
    def _src_port(rng: random.Random) -> int:
        """Ephemeral source port, occasionally the well-known port itself."""
        if rng.random() < 0.18:
            return P2P_PORT
        return rng.randint(32768, 60999)


def dst_port(rng: random.Random) -> int:
    """Destination port for an observation.

    Almost always 8333. The rare deviation is a modelled network feature: a
    non-standard port suggests a node deliberately configured to be less
    conspicuous.
    """
    if rng.random() < 0.012:
        return rng.choice([18333, 8334, 9333, 18444])
    return SENSOR_PORT
