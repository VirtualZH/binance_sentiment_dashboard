#!/usr/bin/env python3
"""Local Binance futures sentiment dashboard server.

The server fetches the 24h quote-volume top 100 USDT perpetual contracts and
keeps the latest three sentiment ratios in memory for the HTML dashboard.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


ROOT_DIR = Path(__file__).resolve().parent
BINANCE_BASE_URL = "https://fapi.binance.com"
SHANGHAI_TZ = timezone(timedelta(hours=8))

UNIVERSE_COUNT = 100
PERIOD = "30m"
REFRESH_SECONDS = 30 * 60
WORKERS = 10
HTTP_TIMEOUT = 20
HTTP_RETRIES = 3
HTTP_BACKOFF = 0.5

BLACKLIST_BASES = {
    "USDT",
    "USDC",
    "FDUSD",
    "BUSD",
    "TUSD",
    "USDE",
    "DAI",
    "PAXG",
    "XAUT",
    "USDP",
    "UST",
    "LUSD",
}

METRIC_ENDPOINTS = {
    "global_ratio": "globalLongShortAccountRatio",
    "top_account_ratio": "topLongShortAccountRatio",
    "top_position_ratio": "topLongShortPositionRatio",
}


@dataclass
class MarketSymbol:
    symbol: str
    base_symbol: str
    volume_rank: int
    quote_volume: float
    last_price: float | None
    price_change_percent: float | None


@dataclass
class SentimentRow:
    symbol: str
    base_symbol: str
    volume_rank: int
    quote_volume: float
    last_price: float | None
    price_change_percent: float | None
    global_ratio: float | None
    top_account_ratio: float | None
    top_position_ratio: float | None
    timestamp_ms: int | None
    data_time: str
    error: str


class DashboardCache:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.rows: list[dict[str, Any]] = []
        self.last_updated: str | None = None
        self.next_update: str | None = None
        self.period = PERIOD
        self.universe_count = UNIVERSE_COUNT
        self.updating = False
        self.error = ""

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "ok": not bool(self.error),
                "rows": self.rows,
                "lastUpdated": self.last_updated,
                "nextUpdate": self.next_update,
                "period": self.period,
                "universeCount": self.universe_count,
                "updating": self.updating,
                "error": self.error,
            }

    def mark_updating(self) -> bool:
        with self.lock:
            if self.updating:
                return False
            self.updating = True
            return True

    def finish(self, rows: list[SentimentRow], error: str = "") -> None:
        now = datetime.now(SHANGHAI_TZ)
        next_update = now + timedelta(seconds=REFRESH_SECONDS)
        with self.lock:
            if rows:
                self.rows = [asdict(row) for row in rows]
            self.last_updated = now.isoformat(timespec="seconds")
            self.next_update = next_update.isoformat(timespec="seconds")
            self.error = error
            self.updating = False


CACHE = DashboardCache()


def shanghai_time_from_ms(timestamp_ms: int | None) -> str:
    if timestamp_ms is None:
        return ""
    return (
        datetime.fromtimestamp(timestamp_ms / 1000, tz=timezone.utc)
        .astimezone(SHANGHAI_TZ)
        .isoformat(timespec="seconds")
    )


def build_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0 (sentiment-dashboard)"})
    retry = Retry(
        total=HTTP_RETRIES,
        connect=HTTP_RETRIES,
        read=HTTP_RETRIES,
        backoff_factor=HTTP_BACKOFF,
        status_forcelist=(418, 429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET"}),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def request_json(session: requests.Session, path: str, params: dict[str, Any] | None = None) -> Any:
    response = session.get(f"{BINANCE_BASE_URL}{path}", params=params, timeout=HTTP_TIMEOUT)
    response.raise_for_status()
    return response.json()


def safe_float(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed):
        return None
    return parsed


def fetch_allowed_symbols(session: requests.Session) -> dict[str, str]:
    payload = request_json(session, "/fapi/v1/exchangeInfo")
    allowed: dict[str, str] = {}
    for item in payload.get("symbols", []):
        if item.get("contractType") != "PERPETUAL":
            continue
        if item.get("status") != "TRADING":
            continue
        if item.get("quoteAsset") != "USDT":
            continue
        if item.get("marginAsset") != "USDT":
            continue
        symbol = item.get("symbol", "")
        if not symbol.endswith("USDT"):
            continue
        base_symbol = symbol[:-4]
        if base_symbol in BLACKLIST_BASES:
            continue
        allowed[symbol] = base_symbol
    return allowed


def fetch_top_volume_symbols(session: requests.Session) -> list[MarketSymbol]:
    allowed_symbols = fetch_allowed_symbols(session)
    payload = request_json(session, "/fapi/v1/ticker/24hr")
    rows: list[MarketSymbol] = []
    for item in payload:
        symbol = item.get("symbol", "")
        if symbol not in allowed_symbols:
            continue
        quote_volume = safe_float(item.get("quoteVolume"))
        if quote_volume is None or quote_volume <= 0:
            continue
        rows.append(
            MarketSymbol(
                symbol=symbol,
                base_symbol=allowed_symbols[symbol],
                volume_rank=0,
                quote_volume=quote_volume,
                last_price=safe_float(item.get("lastPrice")),
                price_change_percent=safe_float(item.get("priceChangePercent")),
            )
        )

    rows.sort(key=lambda row: row.quote_volume, reverse=True)
    top_rows = rows[:UNIVERSE_COUNT]
    for index, row in enumerate(top_rows, start=1):
        row.volume_rank = index
    return top_rows


def fetch_latest_metric(session: requests.Session, endpoint: str, symbol: str) -> tuple[float | None, int | None]:
    payload = request_json(
        session,
        f"/futures/data/{endpoint}",
        {"symbol": symbol, "period": PERIOD, "limit": 1},
    )
    if not payload:
        return None, None
    row = payload[-1]
    ratio = safe_float(row.get("longShortRatio"))
    timestamp = row.get("timestamp")
    try:
        timestamp_ms = int(timestamp)
    except (TypeError, ValueError):
        timestamp_ms = None
    return ratio, timestamp_ms


def fetch_sentiment_row(market_symbol: MarketSymbol) -> SentimentRow:
    session = build_session()
    metric_values: dict[str, float | None] = {
        "global_ratio": None,
        "top_account_ratio": None,
        "top_position_ratio": None,
    }
    timestamps: list[int] = []
    errors: list[str] = []
    try:
        for metric_key, endpoint in METRIC_ENDPOINTS.items():
            try:
                ratio, timestamp_ms = fetch_latest_metric(session, endpoint, market_symbol.symbol)
                metric_values[metric_key] = ratio
                if timestamp_ms is not None:
                    timestamps.append(timestamp_ms)
                if ratio is None:
                    errors.append(f"{metric_key}: 空数据")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{metric_key}: {exc}")
    finally:
        session.close()

    timestamp_ms = max(timestamps) if timestamps else None
    return SentimentRow(
        symbol=market_symbol.symbol,
        base_symbol=market_symbol.base_symbol,
        volume_rank=market_symbol.volume_rank,
        quote_volume=market_symbol.quote_volume,
        last_price=market_symbol.last_price,
        price_change_percent=market_symbol.price_change_percent,
        global_ratio=metric_values["global_ratio"],
        top_account_ratio=metric_values["top_account_ratio"],
        top_position_ratio=metric_values["top_position_ratio"],
        timestamp_ms=timestamp_ms,
        data_time=shanghai_time_from_ms(timestamp_ms),
        error="; ".join(errors),
    )


def collect_rows() -> list[SentimentRow]:
    session = build_session()
    try:
        market_symbols = fetch_top_volume_symbols(session)
    finally:
        session.close()

    rows: list[SentimentRow] = []
    with ThreadPoolExecutor(max_workers=WORKERS) as executor:
        futures = [executor.submit(fetch_sentiment_row, item) for item in market_symbols]
        for future in as_completed(futures):
            rows.append(future.result())

    rows.sort(key=lambda row: row.volume_rank)
    return rows


def refresh_cache() -> None:
    if not CACHE.mark_updating():
        return
    refresh_cache_already_marked()


def refresh_cache_already_marked() -> None:
    logging.info("refresh started")
    try:
        rows = collect_rows()
        valid_count = sum(
            1
            for row in rows
            if row.global_ratio is not None
            or row.top_account_ratio is not None
            or row.top_position_ratio is not None
        )
        error = "" if rows else "没有抓到任何数据"
        CACHE.finish(rows, error)
        logging.info("refresh finished: %s rows, %s valid", len(rows), valid_count)
    except Exception as exc:  # noqa: BLE001
        logging.exception("refresh failed")
        CACHE.finish([], str(exc))


def refresh_async() -> bool:
    if not CACHE.mark_updating():
        return False

    thread = threading.Thread(target=refresh_cache_already_marked, daemon=True)
    thread.start()
    return True


def scheduler_loop() -> None:
    refresh_cache()
    while True:
        time.sleep(REFRESH_SECONDS)
        refresh_cache()


class DashboardHandler(SimpleHTTPRequestHandler):
    server_version = "SentimentDashboard/1.0"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        logging.info("%s - %s", self.address_string(), format % args)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/sentiment":
            self.write_json(CACHE.snapshot())
            return
        if parsed.path == "/api/refresh":
            query = parse_qs(parsed.query)
            wait = query.get("wait", ["0"])[0] == "1"
            if wait:
                refresh_cache()
            else:
                refresh_async()
            self.write_json(CACHE.snapshot())
            return
        if parsed.path == "/":
            self.path = "/index.html"
        super().do_GET()

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def write_json(self, payload: dict[str, Any], status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Binance 多空比排行本地看板")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认 127.0.0.1")
    parser.add_argument("--port", type=int, default=8765, help="监听端口，默认 8765")
    parser.add_argument("--once", action="store_true", help="只抓一次数据并打印摘要，不启动网页服务")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    if args.once:
        refresh_cache()
        snapshot = CACHE.snapshot()
        print(
            json.dumps(
                {
                    "rows": len(snapshot["rows"]),
                    "lastUpdated": snapshot["lastUpdated"],
                    "error": snapshot["error"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0 if snapshot["rows"] else 1

    scheduler = threading.Thread(target=scheduler_loop, daemon=True)
    scheduler.start()

    handler = partial(DashboardHandler, directory=str(ROOT_DIR))
    httpd = ThreadingHTTPServer((args.host, args.port), handler)
    url = f"http://{args.host}:{args.port}"
    logging.info("dashboard listening on %s", url)
    print(f"Binance 多空比看板已启动: {url}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nserver stopped")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
