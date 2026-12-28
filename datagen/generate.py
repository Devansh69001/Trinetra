"""Simulation orchestrator.

Builds an entity population, runs ordinary traffic across a time window, injects
labelled typologies, then broadcasts every transaction through the relay model
to produce network observations.

Two invariants are load bearing:

* **Ground truth never enters the observable dataset.** Labels go to a separate
  file. The observable rows contain only what a real capture would contain, so
  an unsupervised model cannot accidentally see the answer.
* **One seed reproduces the run exactly.** Every random draw comes from a single
  seeded ``random.Random``. A demo that cannot be re-run identically in front of
  judges is not a demo.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal

from datagen.network_sim import NodeIP, RelayNetwork, dst_port, make_node_ip
from datagen.profiles import Entity, build_population
from datagen.tx import Tx
from datagen.typologies import TYPOLOGIES

#: Observations produced per transaction, used to size the population.
_AVG_OBS_PER_TX = 3.0

#: Simulation window. Short enough that a modest entity count produces enough
#: traffic, long enough for temporal features (dormancy, burstiness) to mean
#: something.
DEFAULT_DAYS = 14


@dataclass
class Observation:
    """One row of the observable dataset."""

    timestamp: datetime
    txid: str
    src_ip: str
    dst_ip: str
    src_port: int
    dst_port: int
    input_addresses: list[str]
    input_amounts: list[str]
    output_addresses: list[str]
    output_amounts: list[str]
    fee: str
    script_type: str


@dataclass
class GenerationResult:
    observations: list[Observation]
    transactions: list[Tx]
    entities: list[Entity]
    entity_ips: dict[str, list[NodeIP]]
    days: int
    seed: int
    stats: dict = field(default_factory=dict)


def _diurnal_timestamp(rng: random.Random, spec, start: float, days: int) -> float:
    """Draw a timestamp with the profile's daily activity shape.

    Uniform-random timestamps would make every temporal feature -- hour-of-day
    entropy, burstiness, weekday ratio -- pure noise, and several typologies are
    defined partly by *when* they act.
    """
    day = rng.randrange(days)
    hour = rng.gauss(spec.peak_hour, spec.hour_spread) % 24
    # Wrapped within the day: the minute jitter on a 23:xx draw used to roll
    # into the next day, and on the last day that is past the capture window.
    return start + day * 86400 + (hour * 3600 + rng.uniform(0, 3600)) % 86400


def _population_size(target_rows: int, days: int) -> int:
    """Choose an entity count that lands near the requested row count."""
    from datagen.profiles import PROFILES

    avg_tx_per_day = sum(s.weight * s.tx_per_day for s in PROFILES.values())
    obs_per_entity = avg_tx_per_day * days * _AVG_OBS_PER_TX
    return max(120, math.ceil(target_rows / max(obs_per_entity, 1e-6)))


def generate(
    rows: int = 100_000,
    seed: int = 42,
    days: int = DEFAULT_DAYS,
    typology_rate: float = 0.03,
    entities: int | None = None,
) -> GenerationResult:
    """Run the simulation and return observations plus ground truth."""
    rng = random.Random(seed)

    start = datetime(2026, 8, 1, tzinfo=UTC).timestamp()
    end = start + days * 86400
    n_entities = entities or _population_size(rows, days)
    population = build_population(rng, n_entities)
    relay = RelayNetwork(rng)

    # Each entity broadcasts from its own node IPs.
    entity_ips: dict[str, list[NodeIP]] = {
        e.entity_id: [
            make_node_ip(rng, e.spec.anonymiser_bias)
            for _ in range(rng.randint(e.spec.ip_count_min, e.spec.ip_count_max))
        ]
        for e in population
    }

    # Some entities hand every announcement to one dedicated relay. The relay's
    # own network attribution follows the entity's anonymiser bias: an operator
    # who conceals its origin conceals its relay too.
    entity_relay: dict[str, NodeIP | None] = {
        e.entity_id: (
            make_node_ip(rng, e.spec.anonymiser_bias)
            if rng.random() < e.spec.private_relay else None
        )
        for e in population
    }

    # Each entity transacts mostly with a small, stable set of counterparties.
    #
    # Paying a uniformly random entity every time was both unrealistic and
    # actively harmful: it gave every entity hundreds of one-off counterparty
    # addresses that are received once and never co-spent, which starves entity
    # resolution and produces a transaction graph with no community structure --
    # the very structure link analysis exists to reveal. A contact list is how
    # real economic activity is shaped, and it makes the graph worth drawing.
    contacts: dict[str, list[Entity]] = {}
    for entity in population:
        breadth = {
            "exchange": (40, 90),
            "mining_pool": (30, 70),
            "mixer": (20, 50),
            "darknet_market": (15, 40),
            "merchant": (10, 30),
        }.get(entity.profile.value, (4, 14))
        k = min(rng.randint(*breadth), len(population) - 1)
        contacts[entity.entity_id] = rng.sample(
            [e for e in population if e.entity_id != entity.entity_id], k
        )

    def pick_counterparty(entity: Entity) -> Entity:
        """Usually a known contact; occasionally somebody new."""
        pool = contacts[entity.entity_id]
        if pool and rng.random() < 0.88:
            return rng.choice(pool)
        return rng.choice(population)

    transactions: list[Tx] = []

    # ---- ordinary traffic -------------------------------------------------
    for entity in population:
        expected = entity.spec.tx_per_day * days
        # Poisson via its normal approximation; exact enough at these rates and
        # far cheaper than sampling the distribution directly.
        n_tx = max(0, int(rng.gauss(expected, math.sqrt(max(expected, 1)))))
        for _ in range(n_tx):
            ts = _diurnal_timestamp(rng, entity.spec, start, days)
            from datagen.tx import build_tx, q

            # ---- consolidation pressure --------------------------------
            #
            # Without this the simulation emitted ~11.5 outputs per
            # transaction while consuming ~3.8 inputs. The unspent pool grew
            # without bound, 62% of addresses were received once and never
            # spent, and each became its own singleton cluster -- burying an
            # entity resolution that was otherwise recovering the right
            # entities.
            #
            # Real wallets sweep up accumulated UTXOs, and they do it more
            # eagerly the more they have. Making the probability rise with
            # pool size is self-regulating: the pool cannot run away, and
            # outputs and inputs settle near parity as they do on the real
            # chain.
            pool_size = len(entity.received)
            if pool_size > 25 and rng.random() < min(0.55, pool_size / 110):
                n_in = min(pool_size, rng.randint(6, 20))
                swept = q(Decimal(str(rng.lognormvariate(
                    entity.spec.amount_mu + 1.2, entity.spec.amount_sigma))))
                fee = q(swept * Decimal(str(entity.spec.fee_rate)) * Decimal(str(rng.uniform(0.6, 1.8))))
                if swept > fee:
                    transactions.append(
                        build_tx(rng, entity,
                                 [(entity.receive(rng, fresh=True), q(swept - fee))],
                                 fee, ts, n_inputs=n_in)
                    )
                    continue

            # ---- ordinary spend ----------------------------------------
            n_out = rng.randint(entity.spec.out_min, entity.spec.out_max)
            outputs, counterparties = [], []
            for _ in range(n_out):
                peer = pick_counterparty(entity)
                amount = rng.lognormvariate(entity.spec.amount_mu, entity.spec.amount_sigma)
                # Real payments cluster on round figures; change does not. Without
                # this the change heuristic has no way to tell a payment to a new
                # address from an actual change output.
                if rng.random() < 0.62:
                    amount = round(amount, rng.choice([2, 2, 3]))
                    if amount <= 0:
                        amount = rng.lognormvariate(entity.spec.amount_mu, entity.spec.amount_sigma)
                outputs.append((peer.receive(rng), amount))
                counterparties.append(peer.entity_id)
            # Most spends leave change back to the sender.
            if rng.random() < 0.72:
                change = sum(a for _, a in outputs) * rng.uniform(0.15, 3.0)
                outputs.append((entity.receive(rng, fresh=True), change))

            total = sum(a for _, a in outputs)
            fee = q(total * entity.spec.fee_rate * rng.uniform(0.6, 1.8))
            transactions.append(
                build_tx(rng, entity, [(a, q(v)) for a, v in outputs], fee, ts,
                         counterparties=counterparties)
            )

    # ---- injected typologies ----------------------------------------------
    names = list(TYPOLOGIES)
    weights = [TYPOLOGIES[n][1] for n in names]
    n_actors = max(1, round(len(population) * typology_rate))
    actors = rng.sample(population, min(n_actors, len(population)))

    # Guarantee coverage before sampling by weight. With a small actor count,
    # pure weighted sampling regularly leaves two or three typologies with zero
    # instances, which silently removes whole classes from the evaluation and
    # makes a per-typology PR-AUC table impossible to produce.
    guaranteed = rng.sample(names, min(len(names), len(actors)))
    assignments = [
        *guaranteed,
        *rng.choices(names, weights=weights, k=max(0, len(actors) - len(guaranteed))),
    ]

    # Typologies run on their own clocks -- a darknet vendor sweeps for weeks,
    # a ransomware operator keeps moving funds for days -- and nothing used to
    # stop them at the edge of the capture. Benign traffic stayed inside the
    # window while illicit traffic ran up to six weeks past it, so "still active
    # after the capture ended" became a label leak: P(illicit) rose from 3.4% to
    # 9.1% among entities active after the window, and the dashboard reported
    # 52 days observed for a 14-day capture.
    #
    # A real capture sees whatever falls inside it, so anything after `end` is
    # dropped. This is not the truncation the trim step below refuses to do --
    # that would cut bursts at an arbitrary row count in the middle of the
    # window; this is the window boundary itself. An actor is labelled only if
    # some of its typology is still visible.
    clipped_illicit = 0
    for actor, name in zip(actors, assignments, strict=True):
        fn = TYPOLOGIES[name][0]
        peers = [e for e in population if e.entity_id != actor.entity_id]
        ts = start + rng.uniform(0, days * 86400 * 0.7)
        produced = fn(rng, actor, peers, ts)
        injected = [t for t in produced if t.ts < end]
        clipped_illicit += len(produced) - len(injected)
        if injected:
            actor.label = name
            transactions.extend(injected)

    # ---- trim to the requested size ---------------------------------------
    #
    # Sizing the population is approximate, so the simulation usually produces
    # more traffic than asked for. Truncating the time-sorted stream would be
    # wrong twice over: it discards the tail of the capture window, and it cuts
    # typology bursts in half -- a peeling chain missing its later hops is no
    # longer a peeling chain and would be mislabelled in the ground truth.
    #
    # So: keep every typology transaction intact, and subsample benign traffic
    # to fill the remainder. Both entity-level and transaction-level prevalence
    # are reported so the trimming is visible rather than implied.
    target_tx = max(1, int(rows / _AVG_OBS_PER_TX))
    illicit = [t for t in transactions if t.typology]
    benign = [t for t in transactions if not t.typology]

    room = max(0, target_tx - len(illicit))
    if len(benign) > room:
        benign = rng.sample(benign, room)

    transactions = sorted([*illicit, *benign], key=lambda t: t.ts)

    # ---- broadcast --------------------------------------------------------
    observations: list[Observation] = []
    for tx in transactions:
        ips = entity_ips[tx.origin.entity_id]
        origin_ip = rng.choice(ips)

        # The cross-border typology is defined purely at the network layer: the
        # same entity relaying from several countries within minutes. Give it a
        # fresh foreign node per transaction so the signal exists in the IP
        # columns and nowhere else.
        if tx.typology == "rapid_cross_border":
            origin_ip = make_node_ip(rng, anonymiser_bias=0.5)
            entity_ips[tx.origin.entity_id] = [*ips, origin_ip]

        for peer, next_hop, ts, src_port in relay.observations(
            origin_ip, tx.ts, private_relay=entity_relay[tx.origin.entity_id]
        ):
            observations.append(
                Observation(
                    timestamp=datetime.fromtimestamp(ts, tz=UTC),
                    txid=tx.txid,
                    src_ip=peer.ip,
                    dst_ip=next_hop.ip,
                    src_port=src_port,
                    dst_port=dst_port(rng),
                    input_addresses=list(tx.input_addresses),
                    input_amounts=[f"{a:.8f}" for a in tx.input_amounts],
                    output_addresses=list(tx.output_addresses),
                    output_amounts=[f"{a:.8f}" for a in tx.output_amounts],
                    fee=f"{tx.fee:.8f}",
                    script_type=tx.script_type,
                )
            )
        tx.origin.tx_count += 1

    observations.sort(key=lambda o: o.timestamp)

    # Address count reflects what actually appears in the emitted dataset, not
    # every address the simulation happened to derive along the way.
    emitted_addresses = {
        a for t in transactions for a in (*t.input_addresses, *t.output_addresses)
    }

    labelled = [e for e in population if e.label != "benign"]
    n_illicit_tx = sum(1 for t in transactions if t.typology)
    stats = {
        "rows": len(observations),
        "transactions": len(transactions),
        "entities": len(population),
        "days": days,
        "seed": seed,
        "labelled_entities": len(labelled),
        "typology_counts": {
            name: sum(1 for e in labelled if e.label == name) for name in names
        },
        "illicit_transactions": n_illicit_tx,
        "illicit_tx_share": round(n_illicit_tx / len(transactions), 4) if transactions else 0.0,
        "illicit_tx_after_window": clipped_illicit,
        "addresses": len(emitted_addresses),
        "distinct_ips": len({o.src_ip for o in observations}),
        "obs_per_tx": round(len(observations) / len(transactions), 2) if transactions else 0.0,
    }

    return GenerationResult(
        observations=observations,
        transactions=transactions,
        entities=population,
        entity_ips=entity_ips,
        days=days,
        seed=seed,
        stats=stats,
    )
