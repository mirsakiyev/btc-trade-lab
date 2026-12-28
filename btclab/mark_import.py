"""Read local BTCUSDT mark updates by UTC receipt hour."""

import re
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from itertools import chain
from typing import NamedTuple

from btclab.research.records import Mark, ResearchError, require
from btclab.trade_import import _bytes, _check_memory, _folder, _parquet, _EARLIEST, _HOUR, _NS


_PRICE = re.compile(r"[0-9]{1,15}(?:\.[0-9]{1,8})?").fullmatch


class Gap(NamedTuple):
    start: int
    end: int
    missing: int


class MarkHistory(NamedTuple):
    marks: tuple[Mark, ...]
    duplicates: int
    gaps: tuple[Gap, ...]
    sources: dict[int, str]


def _read_marks(path, data):
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq

        pa.set_cpu_count(1)
        pa.set_io_thread_count(1)
        data = _parquet(path, data)
        require(data[:4] == b"PAR1", f"{path}: invalid Parquet signature")
        i, s = pa.int64(), pa.string()
        fields = [("received_time", i), ("event_time", i), ("symbol", s), ("mark_price", s),
                  ("index_price", s), ("estimated_settle_price", s), ("funding_rate", s),
                  ("next_funding_time", i)]
        with pq.ParquetFile(pa.BufferReader(data), memory_map=False, pre_buffer=False,
                            page_checksum_verification=True) as source:
            require([(f.name, f.type) for f in source.schema_arrow] == fields, f"{path}: wrong schema")
            columns = [name for name, _ in fields[:4]]
            batches = source.iter_batches(batch_size=65536, use_threads=False, columns=columns)
            _check_memory(path)
            for batch in batches:
                yield from zip(*(col.to_pylist() for col in batch.columns), strict=True)
                del batch
                _check_memory(path)  # Before the iterator decodes the next batch.
    except ResearchError:
        raise
    except Exception as exc:
        raise ResearchError(f"{path}: cannot read Parquet ({type(exc).__name__})") from None


def _gaps(marks, start, end):
    previous = start - 1000
    for event in chain((m.event_time for m in marks), (end,)):
        if event <= previous:  # Older updates cannot move the range boundary back.
            continue
        missing = (event - previous + 500) // 1000 - 1
        if missing > 0:
            yield Gap(max(start, previous), event, missing)
        previous = event


def load_marks(raw, start, end, known=None):
    """Load [start, end) by receipt and estimate gaps by event time."""
    require(type(start) is int and type(end) is int and _EARLIEST <= start < end
            and end * _NS < 2**63 and start % _HOUR == end % _HOUR == 0
            and end - start <= 168 * _HOUR, "invalid UTC hour range")
    raw = _folder(raw)
    marks, sources = [], {}
    duplicates = last_event = last_receipt = 0
    for hour in range(start, end, _HOUR):
        stamp = datetime(1970, 1, 1) + timedelta(milliseconds=hour)
        path = raw / "binance_futures" / f"{stamp:%Y-%m-%d/%H}" / "BTCUSDT_mark_price.parquet"
        _check_memory(path)
        try:
            data = _bytes(path)
        except OSError as exc:
            raise ResearchError(f"{path}: {exc}") from exc
        _check_memory(path)
        sources[hour] = sha256(data).hexdigest()
        if known is not None and hour in known:
            require(sources[hour] == known[hour], f"{path}: conflicting source")

        seen = False
        for receipt, event, symbol, value in _read_marks(path, data):
            seen = True
            where = f"{path}, event {event}"
            require(symbol == "BTCUSDT", f"{where}: wrong symbol")
            require(type(value) is str and _PRICE(value), f"{where}: invalid mark price")
            price = Decimal(value)
            require(price > 0, f"{where}: zero mark price")
            require(type(event) is int and type(receipt) is int and _EARLIEST <= event
                    and event * _NS < receipt and hour * _NS <= receipt < (hour + _HOUR) * _NS,
                    f"{where}: invalid mark times or receipt hour")
            require(event >= last_event and receipt >= last_receipt, f"{where}: falling mark times")
            last_receipt = receipt
            if event == last_event:
                require(price == marks[-1].price, f"{where}: conflicting mark price")
                duplicates += 1
                continue
            last_event = event
            available = (receipt + _NS - 1) // _NS
            marks.append(Mark(f"BTCUSDT:mark:{event}", symbol, event, available, price))
        require(seen, f"{path}: empty hour")
        del data
    return MarkHistory(tuple(marks), duplicates, tuple(_gaps(marks, start, end)), sources)
