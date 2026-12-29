"""Compare first post-roll rates with documented BTCUSDT settlements."""

import csv
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from io import BytesIO, TextIOWrapper
from itertools import islice, pairwise
from pathlib import Path
from typing import NamedTuple
from zipfile import ZipFile

from btclab.mark_import import _read_marks
from btclab.research.records import ResearchError, amounts, millis, require, text
from btclab.trade_import import _EARLIEST, _HOUR, _NS, _bytes, _check_memory, _folder

_RATE = re.compile(r"-?[0-9](?:\.[0-9]{1,18})?").fullmatch
_COLUMNS = ["received_time", "event_time", "symbol", "funding_rate", "next_funding_time"]
_MEMBER = "BTCUSDT-fundingRate-2026-11.csv"
# Fingerprint of the independently verified checksum, which stays private.
_REFERENCE = "aff946e63383231d530a350ca400aa521f3e120f00a81ef8523575ffdde29c22"


class Observation(NamedTuple):
    settlement: int
    rate: Decimal | None
    interval: int | None
    event_time: int
    received_time: int
    available_at: int
    source: str
    sha256: str


@dataclass(frozen=True)
class SettledFunding:
    source: str
    sha256: str
    contract: str
    time: int
    rate: Decimal | None = None
    interval: int | None = None
    mark: Decimal | None = None

    def __post_init__(self):
        text(self.source, self.sha256, self.contract)
        require(self.contract == "BTCUSDT", "wrong contract")
        millis(self.time)
        require(_EARLIEST <= self.time and self.time * _NS < 2**63, "invalid settlement time")
        require(any(v is not None for v in (self.rate, self.interval, self.mark)), "empty record")
        if self.rate is not None:
            original = self.rate
            amounts(self, "rate", signed=True)
            if self.rate.is_zero():  # The ledger drops the sign and scale of zero.
                object.__setattr__(self, "rate", Decimal(original))
        if self.mark is not None:
            amounts(self, "mark", positive=True)
        if self.interval is not None:
            millis(self.interval)
            require(0 < self.interval < 10**19, "invalid interval")


class Finding(NamedTuple):
    status: str
    value: Decimal | int | None
    documented: tuple
    observed: Decimal | int | None


class Evidence(NamedTuple):
    time: Finding
    rate: Finding
    interval: Finding
    mark: Finding
    observation: Observation | None
    settled: tuple[SettledFunding, ...]

    @property
    def sufficient(self):
        return (self.rate.status == "confirmed" and self.mark.status == "documented"
                and self.interval.status != "conflict")


class Report(NamedTuple):
    evidence: tuple[Evidence, ...]
    counts: dict
    duplicates: int
    sources: dict[int, str]


def evaluate(raw, hours, settled=(), known=None):
    """Read receipt hours in order, retaining one observation per named settlement."""
    hours = tuple(islice(hours, 745))
    require(1 <= len(hours) <= 744, "invalid UTC hours")
    require(all(type(h) is int and h >= _EARLIEST and h % _HOUR == 0 and (h + _HOUR) * _NS < 2**63
                for h in hours) and all(a < b for a, b in pairwise(hours)), "invalid UTC hours")
    raw = _folder(raw)
    observations, sources = {}, {}
    duplicates = last_event = last_receipt = 0
    due = last_rate = last_roll = None
    for hour in hours:
        # An earlier event could have arrived in an omitted hour, even before the run.
        if hour - _HOUR not in sources:
            coverage_start = hour
        stamp = datetime(1970, 1, 1) + timedelta(milliseconds=hour)
        source = f"binance_futures/{stamp:%Y-%m-%d/%H}/BTCUSDT_mark_price.parquet"
        path = raw / source
        _check_memory(path)
        try:
            data = _bytes(path)
            _check_memory(path)
            digest = sources[hour] = sha256(data).hexdigest()
            if known is not None and hour in known:
                require(digest == known[hour], f"{path}: conflicting source")

            for receipt, event, symbol, value, upcoming in _read_marks(path, data, _COLUMNS):
                where = f"{path}, event {event}"
                require(symbol == "BTCUSDT", f"{where}: wrong symbol")
                require(type(value) is str and _RATE(value), f"{where}: invalid funding rate")
                rate = Decimal(value)
                require(type(event) is int and type(receipt) is int and _EARLIEST <= event
                        and event * _NS < receipt and hour * _NS <= receipt < (hour + _HOUR) * _NS,
                        f"{where}: invalid times or receipt hour")
                require(event >= last_event and receipt >= last_receipt, f"{where}: falling times")
                require(type(upcoming) is int and _EARLIEST <= upcoming and upcoming * _NS < 2**63
                        and upcoming % 1000 == 0, f"{where}: invalid next funding time")
                last_receipt = receipt
                if event == last_event:
                    require(rate == last_rate and upcoming == due, f"{where}: conflicting update")
                    duplicates += 1
                    continue

                available = (receipt + _NS - 1) // _NS
                missing_update = event - last_event >= 1500
                if missing_update or last_event < coverage_start:
                    last_roll = None
                if due is not None and upcoming != due:
                    require(upcoming > due and event >= due, f"{where}: falling or early funding time")
                    # An omitted receipt hour can hide the first rate only if both
                    # the settlement and its last naming update predate coverage.
                    if not missing_update and (due >= coverage_start or last_event >= coverage_start):
                        interval = None if last_roll is None else due - last_roll
                        observations[due] = Observation(due, rate, interval, event, receipt, available, source, digest)
                        last_roll = due
                # Keep the last update naming this settlement until a roll supplies its rate.
                observations[upcoming] = Observation(upcoming, None, None, event, receipt, available, source, digest)
                last_event, last_rate, due = event, rate, upcoming
            require(last_receipt >= hour * _NS, f"{path}: empty hour")
            del data
        except OSError as exc:
            raise ResearchError(f"{path}: {exc}") from exc
        except MemoryError as exc:
            raise ResearchError(f"{path}: out of memory") from exc
    try:
        return _report(observations, settled, duplicates, sources)
    except MemoryError as exc:
        raise ResearchError("funding report: out of memory") from exc


def read_reference(path):
    path = Path(path)
    _check_memory(path)
    try:
        data = _bytes(path)
        _check_memory(path)
        digest = sha256(data).hexdigest()
        require(sha256(digest.encode("ascii")).hexdigest() == _REFERENCE, "wrong SHA-256")
        records = []
        with (ZipFile(BytesIO(data)) as archive, archive.open(_MEMBER) as member,
              TextIOWrapper(member, encoding="ascii", newline="") as stream):
            rows = csv.reader(stream, strict=True)
            require(next(rows, None) == ["calc_time", "funding_interval_hours", "last_funding_rate"], "bad header")
            for time, hours, rate in rows:
                require(time.isdecimal() and hours.isdecimal() and _RATE(rate), "invalid funding row")
                records.append(SettledFunding(_MEMBER, digest, "BTCUSDT", int(time), rate, int(hours) * _HOUR))
        require(records, "no funding rows")
        return tuple(records)
    except Exception as exc:
        raise ResearchError(f"{path}: {exc}") from exc


def _finding(documented, observed):
    docs = tuple(dict.fromkeys(v for v in documented if v is not None))
    if not docs:
        return Finding("missing" if observed is None else "candidate", observed, (), observed)
    if len(docs) > 1 or (observed is not None and observed != docs[0]):
        return Finding("conflict", None, docs, observed)
    if observed is None:
        return Finding("documented", docs[0], docs, None)
    return Finding("confirmed", observed, docs, observed)


def _report(observations, settled, duplicates, sources):
    _check_memory("funding report")
    documented = {}
    for record in settled:
        _check_memory("documented funding")
        documented.setdefault(record.time // 1000 * 1000, {})[record] = None
    statuses = ("confirmed", "documented", "candidate", "missing", "conflict")
    counts = {name: dict.fromkeys(statuses, 0) for name in ("time", "rate", "interval", "mark")}
    result = []
    sufficient = 0
    for time in sorted(observations.keys() | documented.keys()):
        _check_memory("funding settlement")
        obs = observations.get(time)
        records = tuple(documented.get(time, ()))
        when = _finding((time,) if records else (), time if obs else None)
        when = when._replace(documented=tuple(dict.fromkeys(r.time for r in records)))
        rate = _finding((r.rate for r in records), obs.rate if obs else None)
        interval = _finding((r.interval for r in records), obs.interval if obs else None)
        if result and interval.value is not None and interval.value > time - result[-1].time.value:
            interval = interval._replace(status="conflict", value=None)
        mark = _finding((r.mark for r in records), None)
        item = Evidence(when, rate, interval, mark, obs, records)
        result.append(item)
        sufficient += item.sufficient
        for name, totals in counts.items():
            totals[getattr(item, name).status] += 1
    counts["sufficient"] = sufficient
    report = Report(tuple(result), counts, duplicates, sources)
    _check_memory("funding report")
    return report
