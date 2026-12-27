"""How much of an order book a snapshot keeps, whatever the venue."""

# Book levels kept per side in a snapshot: everything within this much of
# the best price, up to `_BOOK_LEVELS` of them.
_BOOK_REACH = 0.10
_BOOK_LEVELS = 20


def near_best(levels: list[tuple[float, float]]) -> list[list[float]]:
    """The `[price, contracts]` levels, sorted best first, near the best price."""
    if not levels:
        return []
    best = levels[0][0]
    return [
        [price, qty] for price, qty in levels if price <= best + _BOOK_REACH + 1e-9
    ][:_BOOK_LEVELS]
