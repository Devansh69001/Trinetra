"""Union-Find (disjoint set) with path compression and union by size.

Used to collapse addresses into entities under the common-input-ownership
heuristic. Near-linear in practice, which matters because the address count
grows faster than the transaction count.
"""

from __future__ import annotations


class UnionFind:
    """Disjoint-set forest over arbitrary hashable items."""

    def __init__(self) -> None:
        self._parent: dict[str, str] = {}
        self._size: dict[str, int] = {}

    def add(self, item: str) -> None:
        if item not in self._parent:
            self._parent[item] = item
            self._size[item] = 1

    def find(self, item: str) -> str:
        self.add(item)
        root = item
        while self._parent[root] != root:
            root = self._parent[root]
        # Path compression: re-point everything on the way to the root.
        while self._parent[item] != root:
            self._parent[item], item = root, self._parent[item]
        return root

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return
        # Union by size keeps the tree shallow.
        if self._size[ra] < self._size[rb]:
            ra, rb = rb, ra
        self._parent[rb] = ra
        self._size[ra] += self._size[rb]

    def union_all(self, items: list[str]) -> None:
        """Merge every item into one set.

        The single-item case must still *register* the item. It previously fell
        straight through the loop without calling ``add``, so an address spent
        alone -- a single-input transaction, which is a large share of them --
        was never entered into the structure at all and ended up with no entity.
        Nothing downstream noticed: it simply vanished from ``tx_entity`` and
        from every feature computed over it.
        """
        if not items:
            return
        first = items[0]
        self.add(first)
        for other in items[1:]:
            self.union(first, other)

    def groups(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for item in self._parent:
            out.setdefault(self.find(item), []).append(item)
        return out

    def __len__(self) -> int:
        return len(self._parent)
