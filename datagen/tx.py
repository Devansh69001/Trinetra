"""The simulated transaction record and its construction helper.

Kept in its own module so the typology generators and the main simulation loop
can share it without importing each other.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from decimal import Decimal

from datagen.profiles import Entity, make_txid
from trinetra.schemas import SATOSHI


@dataclass
class Tx:
    """One simulated transaction, before it is broadcast.

    Amounts are ``Decimal`` throughout for the same reason the production schema
    insists on it: a generator that emits float-rounded satoshi values would
    manufacture the very anomalies the detector is supposed to find.
    """

    txid: str
    ts: float  # epoch seconds
    origin: Entity
    input_addresses: list[str]
    input_amounts: list[Decimal]
    output_addresses: list[str]
    output_amounts: list[Decimal]
    fee: Decimal
    script_type: str
    #: Ground-truth typology tag; empty for ordinary traffic.
    typology: str = ""
    #: Entities receiving outputs, recorded for ground truth only. Never emitted
    #: into the observable dataset -- the detector must infer counterparties.
    counterparties: list[str] = field(default_factory=list)

    @property
    def total_output(self) -> Decimal:
        return sum(self.output_amounts, Decimal("0"))

    @property
    def total_input(self) -> Decimal:
        return sum(self.input_amounts, Decimal("0"))


def q(value: Decimal | float | str) -> Decimal:
    """Quantize to one satoshi, routing floats through str to avoid binary noise."""
    if isinstance(value, float):
        value = str(value)
    return Decimal(value).quantize(SATOSHI)


def build_tx(
    rng: random.Random,
    origin: Entity,
    outputs: list[tuple[str, Decimal]],
    fee: Decimal,
    ts: float,
    *,
    typology: str = "",
    n_inputs: int | None = None,
    counterparties: list[str] | None = None,
    inputs: list[str] | None = None,
) -> Tx:
    """Assemble a balanced transaction.

    Outputs and fee are chosen by the caller; inputs are then derived to satisfy
    ``inputs == outputs + fee`` exactly. Real captures do not always balance --
    partial visibility is normal -- but a generator that produced unbalanced
    transactions would make ``balance_error`` a label leak rather than the
    data-quality metric it is meant to be.
    """
    out_addrs = [addr for addr, _ in outputs]
    out_amounts = [q(amt) for _, amt in outputs]
    total_out = sum(out_amounts, Decimal("0"))
    fee = q(fee)
    required = total_out + fee

    if inputs:
        # The caller named the coins: a typology whose shape depends on which
        # outputs are spent together.
        n_inputs = len(inputs)
    elif n_inputs is None:
        # Real wallets routinely co-spend several UTXOs to cover a payment.
        # An earlier version made 62% of transactions single-input, which starved
        # common-input-ownership of the co-spending it depends on and left
        # clustering at roughly one entity per address.
        n_inputs = 1 if rng.random() < 0.30 else rng.randint(2, 8)
    n_inputs = max(1, n_inputs)

    if n_inputs == 1:
        in_amounts = [required]
    else:
        # Split the required total into n positive parts via random cut points,
        # then fix any rounding drift on the last part so the sum stays exact.
        cuts = sorted(rng.random() for _ in range(n_inputs - 1))
        shares, prev = [], 0.0
        for c in [*cuts, 1.0]:
            shares.append(max(c - prev, 0.001))
            prev = c
        scale = sum(shares)
        in_amounts = [q(required * Decimal(str(s / scale))) for s in shares]
        drift = required - sum(in_amounts, Decimal("0"))
        in_amounts[-1] = q(in_amounts[-1] + drift)

    in_addrs = (origin.spend_exactly(inputs) if inputs
                else origin.spend_inputs(rng, len(in_amounts)))

    return Tx(
        txid=make_txid(rng),
        ts=ts,
        origin=origin,
        input_addresses=in_addrs,
        input_amounts=in_amounts,
        output_addresses=out_addrs,
        output_amounts=out_amounts,
        fee=fee,
        script_type=rng.choice(origin.spec.scripts),
        typology=typology,
        counterparties=counterparties or [],
    )
