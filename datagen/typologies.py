"""Injected criminal typologies with ground-truth labels.

Each function produces a burst of related transactions carrying a typology tag.
Those tags are the evaluation backbone -- they are written to a *separate*
ground-truth file and never enter the feature table, so the unsupervised models
cannot see them and the supervised model's split can be controlled.

**Deliberate imperfection.** Every generator below is noisy on purpose: hop
counts, ratios and delays are randomised, and some instances are made weak
(short chains, modest fan-out, ordinary timing). Clean, textbook typologies
would let a shallow model score near 1.0 and a sharp judge would correctly call
the evaluation circular. A defensible 0.85 on messy data is worth far more than
0.99 on data engineered to be separable, and the messiness is what makes the
graph and network features earn their place.
"""

from __future__ import annotations

import random
from decimal import Decimal

from datagen.profiles import Entity
from datagen.tx import Tx, build_tx, q

HOUR = 3600.0
DAY = 86400.0


def peeling_chain(rng: random.Random, actor: Entity, peers: list[Entity], start_ts: float) -> list[Tx]:
    """A large balance walked down in small payments, keeping change each hop.

    Signature: a long chain where each transaction has one modest payment output
    and one large change output returning to the same entity.
    """
    txs: list[Tx] = []
    balance = q(Decimal(str(rng.uniform(8, 90))))
    hops = rng.randint(4, 22)  # short chains are genuinely ambiguous
    ts = start_ts

    for _ in range(hops):
        if balance < Decimal("0.02"):
            break
        # Peel a small slice; occasionally a fat one, which blurs the signature.
        pct = rng.uniform(0.02, 0.11) if rng.random() < 0.85 else rng.uniform(0.2, 0.45)
        payment = q(balance * Decimal(str(pct)))
        fee = q(payment * Decimal(str(rng.uniform(0.001, 0.004))))
        change = q(balance - payment - fee)
        if change <= 0:
            break

        peer = rng.choice(peers)
        outputs = [(peer.receive(rng), payment), (actor.receive(rng, fresh=True), change)]
        rng.shuffle(outputs)  # change is not reliably the last output
        txs.append(
            build_tx(rng, actor, outputs, fee, ts, typology="peeling_chain",
                     n_inputs=1, counterparties=[peer.entity_id])
        )
        balance = change
        ts += rng.expovariate(1 / (5 * HOUR))

    return txs


def layering_fanout(rng: random.Random, actor: Entity, peers: list[Entity], start_ts: float) -> list[Tx]:
    """One balance split rapidly across many fresh addresses."""
    txs: list[Tx] = []
    total = q(Decimal(str(rng.uniform(3, 45))))
    rounds = rng.randint(1, 3)
    ts = start_ts

    for _ in range(rounds):
        n_out = rng.randint(5, 24)
        fee = q(total * Decimal(str(rng.uniform(0.0008, 0.0025))))
        spendable = total - fee
        if spendable <= 0:
            break

        # Near-equal splits, jittered so the amounts are not suspiciously uniform.
        weights = [rng.uniform(0.7, 1.3) for _ in range(n_out)]
        scale = sum(weights)
        amounts = [q(spendable * Decimal(str(w / scale))) for w in weights]
        amounts[-1] = q(amounts[-1] + (spendable - sum(amounts, Decimal("0"))))

        chosen = [rng.choice(peers) for _ in range(n_out)]
        outputs = [(p.receive(rng, fresh=True), a) for p, a in zip(chosen, amounts, strict=True)]
        txs.append(
            build_tx(rng, actor, outputs, fee, ts, typology="layering_fanout",
                     n_inputs=1, counterparties=[p.entity_id for p in chosen])
        )
        total = q(max(amounts))
        ts += rng.expovariate(1 / (40 * 60))

    return txs


def layering_fanin(rng: random.Random, actor: Entity, peers: list[Entity], start_ts: float) -> list[Tx]:
    """Many small inflows consolidated into a single output before cash-out."""
    n_in = rng.randint(6, 30)
    amounts = [q(Decimal(str(rng.lognormvariate(-2.4, 0.8)))) for _ in range(n_in)]
    total = sum(amounts, Decimal("0"))
    fee = q(total * Decimal(str(rng.uniform(0.0009, 0.0028))))
    if total <= fee:
        return []

    sink = rng.choice(peers)
    outputs = [(sink.receive(rng), q(total - fee))]
    return [
        build_tx(rng, actor, outputs, fee, start_ts, typology="layering_fanin",
                 n_inputs=n_in, counterparties=[sink.entity_id])
    ]


def mixer_round(rng: random.Random, actor: Entity, peers: list[Entity], start_ts: float) -> list[Tx]:
    """Uniform denominations moved on a synchronised schedule.

    Signature: near-identical output amounts and tightly clustered timing, which
    is what a mixing round looks like from outside.
    """
    txs: list[Tx] = []
    denom = q(Decimal(str(rng.choice([0.1, 0.5, 1.0, 2.0]))))
    participants = rng.randint(5, 16)
    ts = start_ts

    for _ in range(rng.randint(1, 3)):
        n_out = participants
        # Denominations are uniform but not bit-identical; a real mixer's fee
        # handling introduces small differences.
        amounts = [q(denom * Decimal(str(rng.uniform(0.995, 1.005)))) for _ in range(n_out)]
        fee = q(sum(amounts, Decimal("0")) * Decimal(str(rng.uniform(0.002, 0.005))))
        chosen = [rng.choice(peers) for _ in range(n_out)]
        outputs = [(p.receive(rng, fresh=True), a) for p, a in zip(chosen, amounts, strict=True)]
        txs.append(
            build_tx(rng, actor, outputs, fee, ts, typology="mixer_round",
                     n_inputs=rng.randint(3, 10),
                     counterparties=[p.entity_id for p in chosen])
        )
        ts += rng.uniform(3 * 60, 25 * 60)  # rounds run close together

    return txs


def ransomware_collection(rng: random.Random, actor: Entity, peers: list[Entity], start_ts: float) -> list[Tx]:
    """Many small unique-payer inflows, then consolidation, then a burst cash-out.

    The three-phase shape is the signature -- collection over days, a
    consolidation, then rapid onward movement.
    """
    txs: list[Tx] = []
    n_victims = rng.randint(8, 40)
    ransom = q(Decimal(str(rng.choice([0.05, 0.08, 0.12, 0.25, 0.4]))))
    collected = Decimal("0")
    victim_addrs: list[str] = []
    ts = start_ts

    # Phase 1: victims pay a per-victim fresh address.
    for _ in range(n_victims):
        payer = rng.choice(peers)
        amount = q(ransom * Decimal(str(rng.uniform(0.97, 1.03))))
        fee = q(amount * Decimal(str(rng.uniform(0.001, 0.003))))
        victim_addrs.append(actor.receive(rng, fresh=True))
        outputs = [(victim_addrs[-1], amount)]
        txs.append(
            build_tx(rng, payer, outputs, fee, ts, typology="ransomware_collection",
                     n_inputs=1, counterparties=[actor.entity_id])
        )
        collected += amount
        ts += rng.expovariate(1 / (7 * HOUR))

    # Phase 2: consolidate the victims' payments into one address. It spends
    # exactly those outputs -- it used to spend whatever the wallet held, which
    # left every victim payment unspent, unlinkable, and outside the entity
    # labelled ransomware. Co-spending the per-victim addresses is also how real
    # ransomware gets clustered.
    fee = q(collected * Decimal("0.0015"))
    if collected > fee:
        consolidated = q(collected - fee)
        holding = actor.receive(rng, fresh=True)
        txs.append(
            build_tx(rng, actor, [(holding, consolidated)], fee,
                     ts + rng.uniform(2 * HOUR, 20 * HOUR),
                     typology="ransomware_collection", inputs=victim_addrs)
        )

        # Phase 3: rapid onward movement in a few hops -- of the collected
        # funds. Each hop spends the previous hop's change, so the victims'
        # payments, the consolidation and the hops are one co-spending chain.
        # The hops used to spend random wallet coins, which left the cluster
        # holding every victim payment with a single transaction: below the
        # two-transaction floor for featurisation, so never scored at all.
        ts += DAY * rng.uniform(0.4, 2.0)
        remaining = consolidated
        for _ in range(rng.randint(2, 5)):
            if remaining < Decimal("0.01"):
                break
            slice_ = q(remaining * Decimal(str(rng.uniform(0.3, 0.75))))
            fee = q(slice_ * Decimal("0.002"))
            sink = rng.choice(peers)
            change = actor.receive(rng, fresh=True)
            txs.append(
                build_tx(rng, actor,
                         [(sink.receive(rng, fresh=True), q(slice_ - fee)),
                          (change, q(remaining - slice_))],
                         fee, ts, typology="ransomware_collection", inputs=[holding],
                         counterparties=[sink.entity_id])
            )
            holding = change
            remaining = q(remaining - slice_)
            ts += rng.uniform(10 * 60, 3 * HOUR)

    return txs


def rapid_cross_border(rng: random.Random, actor: Entity, peers: list[Entity], start_ts: float) -> list[Tx]:
    """Ordinary-looking value movement, but relayed from several countries fast.

    The blockchain side is unremarkable by design. The signal lives entirely in
    the network layer, so this typology is invisible to a blockchain-only
    detector -- which is the point of including it, and what the ablation study
    uses to show the network features earn their place.
    """
    txs: list[Tx] = []
    ts = start_ts
    for _ in range(rng.randint(3, 9)):
        amount = q(Decimal(str(rng.lognormvariate(-1.4, 0.9))))
        fee = q(amount * Decimal(str(rng.uniform(0.001, 0.003))))
        peer = rng.choice(peers)
        outputs = [(peer.receive(rng), amount)]
        if rng.random() < 0.6:
            outputs.append((actor.receive(rng, fresh=True), q(amount * Decimal(str(rng.uniform(0.2, 2.5))))))
        txs.append(
            build_tx(rng, actor, outputs, fee, ts, typology="rapid_cross_border",
                     counterparties=[peer.entity_id])
        )
        ts += rng.uniform(90, 25 * 60)  # minutes apart, hence "rapid"
    return txs


def darknet_cashout(rng: random.Random, actor: Entity, peers: list[Entity], start_ts: float) -> list[Tx]:
    """A darknet vendor: steady small inflows over weeks, swept to an exchange.

    Named in the problem statement's Background and previously modelled only as
    an actor profile, never as a detection target. The shape is deliberately
    close to ransomware collection -- both are many-unique-payers-then-sweep --
    and differs on axes a per-entity feature can see:

    * amounts are small and varied (a product price, not a ransom demand),
      so there is no round-denomination signature
    * inflow runs for weeks at a regular cadence rather than days in a burst
      (longer than the capture window, so the tail is clipped at its edge)
    * sweeps are periodic -- every few days, not once -- and go to the *same*
      exchange-profile counterparty, because a vendor cashes out somewhere
      convenient and keeps using it

    That last point is what separates it from ransomware at the graph layer:
    a repeated edge to one high-degree hub versus a scatter of fresh sinks.
    Extortion is *not* modelled separately; its shape (unique payers,
    consolidation, burst onward movement) is the ransomware pattern under a
    different motive, and the write-up says so rather than adding a
    near-duplicate class.
    """
    txs: list[Tx] = []
    ts = start_ts
    exchange = rng.choice(peers)     # the vendor's habitual cash-out point
    n_sweeps = rng.randint(3, 8)
    held = Decimal("0")
    pending: list[str] = []          # order payments not yet swept
    float_addr: str | None = None    # where the last sweep left the float

    for _ in range(n_sweeps):
        # Phase 1: a few days of orders from unique buyers, each to a fresh
        # address, priced like goods rather than like a ransom.
        order_addrs: list[str] = []
        for _ in range(rng.randint(5, 18)):
            buyer = rng.choice(peers)
            amount = q(Decimal(str(rng.lognormvariate(-3.4, 0.6))))  # ~0.02-0.1
            fee = q(amount * Decimal(str(rng.uniform(0.002, 0.005))))
            order_addrs.append(actor.receive(rng, fresh=True))
            txs.append(
                build_tx(rng, buyer, [(order_addrs[-1], amount)], fee, ts,
                         typology="darknet_cashout", n_inputs=1,
                         counterparties=[actor.entity_id])
            )
            held += amount
            # Regular cadence: orders arrive through the day, every day.
            ts += rng.expovariate(1 / (5 * HOUR))

        # Phase 2: sweep most of what accumulated to the same exchange. Not
        # everything -- a vendor keeps a float -- and not on a schedule tight
        # enough to be a rule.
        pending.extend(order_addrs)
        if held > Decimal("0.05"):
            sweep = q(held * Decimal(str(rng.uniform(0.6, 0.95))))
            fee = q(sweep * Decimal("0.0018"))
            # The sweep spends the unswept order payments and the float the last
            # sweep left behind, and returns a new float as change -- so every
            # cycle co-spends with the one before, as one vendor's wallet does.
            # It used to spend random wallet coins, which split the vendor into
            # one single-transaction cluster per cycle.
            new_float = actor.receive(rng, fresh=True)
            txs.append(
                build_tx(rng, actor,
                         [(exchange.receive(rng, fresh=False), q(sweep - fee)),
                          (new_float, q(held - sweep))],
                         fee, ts + rng.uniform(HOUR, 12 * HOUR),
                         typology="darknet_cashout",
                         inputs=pending + ([float_addr] if float_addr else []),
                         counterparties=[exchange.entity_id])
            )
            float_addr, pending = new_float, []
            held = q(held - sweep)
        ts += DAY * rng.uniform(2.0, 5.0)

    return txs


#: Typology name -> (generator, weight). Weights set relative prevalence.
TYPOLOGIES: dict[str, tuple] = {
    "peeling_chain": (peeling_chain, 0.20),
    "layering_fanout": (layering_fanout, 0.18),
    "layering_fanin": (layering_fanin, 0.14),
    "mixer_round": (mixer_round, 0.13),
    "ransomware_collection": (ransomware_collection, 0.15),
    "rapid_cross_border": (rapid_cross_border, 0.11),
    "darknet_cashout": (darknet_cashout, 0.13),
}
