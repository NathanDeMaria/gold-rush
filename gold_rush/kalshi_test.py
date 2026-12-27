import asyncio
import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from . import pull as pull_module
from .kalshi import (
    KALSHI,
    Kalshi,
    book_levels,
    event_day,
    games_from_markets,
    price_points,
)
from .leagues import league
from .pull import snapshot_spread_books
from .store import LocalStore
from .types import PricePoint

TESTDATA = Path(__file__).parent / "testdata"


def _load(name: str) -> dict:
    return json.loads((TESTDATA / name).read_text())


def test_event_day() -> None:
    assert event_day("KXNFLGAME-26SEP24ATLGB") == date(2026, 9, 24)
    assert event_day("KXNCAAMBGAME-26MAR01FSUDUKE") == date(2026, 3, 1)
    assert event_day("KXNFLGAME") is None


def test_an_event_with_two_team_markets_is_a_game() -> None:
    markets = _load("kalshi_markets_live.json")["markets"]

    games, odd = games_from_markets(markets, "nfl", "KXNFLGAME", historical=False)

    assert odd == []
    [game] = games
    assert game.venue == KALSHI
    assert game.event == "KXNFLGAME-26SEP24ATLGB"
    assert game.day == date(2026, 9, 24)
    assert [side.code for side in game.sides] == ["ATL", "GB"]
    assert [side.names for side in game.sides] == [("Atlanta",), ("Green Bay",)]
    assert game.sides[1].contract == "KXNFLGAME-26SEP24ATLGB-GB"
    assert game.kickoff is None
    assert game.opened is not None and game.closed is not None
    assert game.opened < game.closed
    assert game.extra == {"series": "KXNFLGAME", "historical": False}


def test_a_historical_listing_is_marked_so_its_history_is_asked_there() -> None:
    markets = _load("kalshi_markets_historical.json")["markets"]

    [game], _ = games_from_markets(markets, "nfl", "KXNFLGAME", historical=True)

    assert game.event == "KXNFLGAME-26JAN10GBCHI"
    assert game.extra["historical"] is True


def test_an_event_without_two_team_markets_is_reported_not_guessed() -> None:
    [one, _] = _load("kalshi_markets_live.json")["markets"]
    tie = {**one, "ticker": "KXNFLGAME-26SEP24ATLGB-TIE"}

    games, odd = games_from_markets([one, tie], "nfl", "KXNFLGAME", historical=False)

    assert games == []
    assert odd == ["KXNFLGAME-26SEP24ATLGB"]


def test_a_tie_market_is_left_out_of_the_sides() -> None:
    markets = _load("kalshi_markets_live.json")["markets"]
    tie = {**markets[0], "ticker": "KXNFLGAME-26SEP24ATLGB-TIE"}

    [game], odd = games_from_markets(
        [*markets, tie], "nfl", "KXNFLGAME", historical=False
    )

    assert odd == []
    assert [side.code for side in game.sides] == ["ATL", "GB"]


def test_live_candles_read_the_dollar_fields() -> None:
    candles = _load("kalshi_candlesticks_live.json")["candlesticks"]

    points = price_points(candles)

    assert len(points) == len(candles)
    last = candles[-1]
    assert points[-1] == PricePoint(
        at=last["end_period_ts"],
        price=float(last["price"]["close_dollars"]) if last["price"] else None,
        bid=float(last["yes_bid"]["close_dollars"]),
        ask=float(last["yes_ask"]["close_dollars"]),
        volume=float(last["volume_fp"]),
    )


def test_historical_candles_read_the_plain_fields() -> None:
    candles = _load("kalshi_candlesticks_historical.json")["candlesticks"]

    points = price_points(candles)

    last = candles[-1]
    assert points[-1].price == float(last["price"]["close"])
    assert points[-1].bid == float(last["yes_bid"]["close"])
    assert points[-1].volume == float(last["volume"])


def test_an_hour_nobody_traded_still_has_its_quotes() -> None:
    [point] = price_points(
        [
            {
                "end_period_ts": 1789491600,
                "price": {},
                "volume_fp": "0.00",
                "yes_bid": {"close_dollars": "0.2400"},
                "yes_ask": {"close_dollars": "0.7200"},
            }
        ]
    )

    assert point == PricePoint(1789491600, None, 0.24, 0.72, 0.0)
    assert datetime.fromtimestamp(point.at, UTC).year == 2026


class _ListingHttp:
    """Answers the two requests a listing makes, and keeps what was asked."""

    def __init__(self, markets: list[dict]) -> None:
        self.markets = markets
        self.asked: list[dict[str, Any]] = []

    async def get_json(self, url: str, params: dict[str, Any] | None = None) -> dict:
        if url.endswith("/historical/cutoff"):
            return {"market_settled_ts": "2026-08-01T00:00:00Z"}
        self.asked.append(params or {})
        return {"markets": self.markets, "cursor": ""}


def _open_market(team: str, close: str) -> dict:
    return {
        "ticker": f"KXNFLGAME-26OCT01SFLA-{team}",
        "event_ticker": "KXNFLGAME-26OCT01SFLA",
        "yes_sub_title": team,
        "open_time": "2026-09-24T14:00:00Z",
        "close_time": close,
        "status": "active",
    }


def test_an_open_market_is_listed_before_its_game() -> None:
    """Thursday's game, listed on Wednesday, while its market is still open.

    An open market is scheduled to close about two days after the game --
    here 2026-10-04 00:15 UTC for a 2026-10-01 game -- so a close-time filter
    that stops three days past the last day asked for misses it.
    """
    http = _ListingHttp(
        [
            _open_market("SF", "2026-10-04T00:15:00Z"),
            _open_market("LA", "2026-10-04T00:15:00Z"),
        ]
    )

    games, _ = asyncio.run(
        Kalshi(cast(Any, http)).games(
            league("nfl"), date(2026, 9, 30), date(2026, 10, 1)
        )
    )

    [asked] = http.asked
    closes = datetime(2026, 10, 4, 0, 15, tzinfo=UTC).timestamp()
    assert asked["max_close_ts"] > closes
    assert [game.day for game in games] == [date(2026, 10, 1)]


def test_a_yes_is_bought_from_the_no_bids_and_a_no_from_the_yes_bids() -> None:
    book = {
        "yes_dollars": [["0.0100", "53210.01"], ["0.4000", "5.00"], ["0.4500", "7.50"]],
        "no_dollars": [["0.5000", "3.00"], ["0.5200", "20.00"]],
    }

    yes, no = book_levels(book)

    assert yes == [[0.48, 20.0], [0.5, 3.0]]
    # The penny bid is far past ten cents of the best.
    assert no == [[0.55, 7.5], [0.6, 5.0]]
    assert book_levels({}) == ([], [])


class _BooksHttp:
    """Kalshi's market list and batch order books, a hundred tickers at most."""

    def __init__(self, count: int) -> None:
        self.tickers = [f"KXNCAAWBSPREAD-26DEC28AB-A{i}" for i in range(count)]
        self.asked: list[int] = []

    async def get_json(self, url: str, params: dict[str, Any] | None = None) -> Any:
        assert params is not None
        if url.endswith("/markets"):
            assert params["status"] == "open"
            return {"markets": [{"ticker": t} for t in self.tickers]}
        self.asked.append(len(params["tickers"]))
        return {
            "orderbooks": [
                {"ticker": t, "orderbook_fp": {"yes_dollars": [["0.4", "1"]]}}
                for t in params["tickers"]
            ]
        }


def test_books_are_asked_for_a_hundred_at_a_time() -> None:
    http = _BooksHttp(250)
    client = Kalshi(cast(Any, http))

    async def read() -> dict[str, dict]:
        markets = await client.open_spreads(league("womens"))
        return await client.books([m["ticker"] for m in markets])

    books = asyncio.run(read())

    assert list(books) == http.tickers
    assert http.asked == [100, 100, 50]


async def test_spread_books_are_snapshot_by_game_for_leagues_with_a_series(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    event = "KXNCAAWBSPREAD-26DEC28AB"

    async def open_spreads(self: Kalshi, spec: Any) -> list[dict]:
        return [
            {"ticker": f"{event}-A{n}", "event_ticker": event, "floor_strike": n - 0.5}
            for n in (4, 7)
        ]

    async def books(self: Kalshi, tickers: list[str]) -> dict[str, dict]:
        return {tickers[0]: {"no_dollars": [["0.52", "20"]]}, tickers[1]: {}}

    monkeypatch.setattr(pull_module.Kalshi, "open_spreads", open_spreads)
    monkeypatch.setattr(pull_module.Kalshi, "books", books)

    written, failures = await snapshot_spread_books(
        ["nfl", "womens"], store=LocalStore(tmp_path)
    )

    assert failures == []
    [key] = written
    assert key.startswith("markets/_books/kalshi_spreads/womens/")
    [game] = json.loads((tmp_path / key).read_text())["games"]
    assert game["event"] == event
    [strike] = game["strikes"]
    assert strike["strike"] == 3.5
    assert strike["yes"] == [[0.48, 20.0]]
    assert strike["no"] == []


async def test_a_spread_listing_that_fails_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def down(self: Kalshi, spec: Any) -> list[dict]:
        raise ConnectionError("listing is down")

    monkeypatch.setattr(pull_module.Kalshi, "open_spreads", down)

    written, failures = await snapshot_spread_books(
        ["womens"], store=LocalStore(tmp_path)
    )

    assert written == []
    assert failures == ["kalshi_spreads/womens: ConnectionError('listing is down')"]
