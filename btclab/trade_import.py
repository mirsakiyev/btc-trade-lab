"""Import local BTCUSDT trade files into complete UTC minutes."""

import ctypes
import os
import re
import stat
import sys
from base64 import b64decode
from bisect import bisect_left
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal, DecimalException, localcontext
from hashlib import sha256
from itertools import pairwise
from pathlib import Path
from secrets import token_hex
from typing import NamedTuple

from btclab.candles import aggregate
from btclab.ledger.money import ARITHMETIC
from btclab.research.records import MINUTE, MinuteBar, ResearchError, require


_ROOT = Path(__file__).resolve().parents[1]
_DAY = timedelta(days=1)
_HOUR = 60 * MINUTE
_NS = 1_000_000
_EARLIEST = 1_567_296_000_000  # 2019-09-01 UTC
_ZSTD = re.compile(rb"\x28\xb5\x2f\xfd|[\x50-\x5f]\x2a\x4d\x18").match
_PRICE = re.compile(r"[0-9]{1,15}(?:\.[0-9]0*)?").fullmatch
_QUANTITY = re.compile(r"[0-9]{1,15}(?:\.[0-9]{1,3}0*)?").fullmatch
_HEADER = b"start,open,high,low,close,volume,trades,first_id,last_id,available_at\n"


class Summary(NamedTuple):
    path: Path
    minutes: int
    market_trades: int
    special_trades: int
    written: bool


class _Row(NamedTuple):
    bar: MinuteBar
    at: int
    trades: int
    first: int
    last: int


def _free_memory():
    # MEMORYSTATUSEX starts with two DWORDs (length and load), then seven DWORDLONGs.
    status = (ctypes.c_uint64 * 8)(64)
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return min(status[2], status[4])  # ullAvailPhys, ullAvailPageFile


def _check_memory(path):
    try:
        free = _free_memory()
    except Exception:
        free = None
    require(type(free) is int and free >= 2**31,
            f"{path}: available physical memory or remaining commit capacity below 2 GiB or unknown")


def _size(path, mib):
    size = path.stat().st_size
    require(size <= mib << 20, f"{path}: file size exceeds {mib} MiB")
    _folder(path)  # Check resolved links below the supplied folder too.
    return size


def _bytes(path):
    size = _size(path, 256)
    with path.open("rb") as f:
        data = f.read(size + 1)
    require(len(data) == size, f"{path}: file size changed")
    return data


def _parquet(path, data):
    if not _ZSTD(data):
        return data
    import pyarrow as pa

    content = bytearray()
    with pa.CompressedInputStream(pa.BufferReader(data), "zstd") as stream:
        while True:
            _check_memory(path)
            block = stream.read(1 << 20)
            if not block:
                break
            require(len(content) + len(block) <= 256 << 20, f"{path}: decompressed size exceeds 256 MiB")
            content.extend(block)
    require(content[:4] == content[-4:] == b"PAR1", f"{path}: invalid Parquet signature")
    return content


def _chunks(source, footer, path):
    spans, total = [], 0
    for i in range(source.num_row_groups):
        group = source.metadata.row_group(i)
        total += group.num_rows
        require(group.num_columns == 9, f"{path}: wrong column count")
        for j, name in enumerate(source.schema_arrow.names):
            col = group.column(j)
            require(not col.metadata and not col.file_path, f"{path}: unexpected column metadata or file path")
            require(col.path_in_schema == name, f"{path}: wrong column path for {name}")
            require(col.physical_type == source.schema.column(j).physical_type, f"{path}: wrong physical type")
            require(col.num_values == group.num_rows, f"{path}: wrong value count for {name}")
            stats = col.statistics
            require(not (stats and stats.null_count), f"{path}: null in {name}")
            data = col.data_page_offset
            dictionary = col.dictionary_page_offset if col.has_dictionary_page else data
            start = min(data, dictionary)
            end = start + col.total_compressed_size
            require(4 <= start <= max(data, dictionary) < end <= footer, f"{path}: invalid chunk range")
            spans.append((start, end))
    require(all(a[1] <= b[0] for a, b in pairwise(sorted(spans))), f"{path}: overlapping chunks")
    _check_memory(path)
    require(source.metadata.num_rows == total == source.scan_contents(batch_size=65536),
            f"{path}: inconsistent Parquet row count")


def read_trades(path, data=None):
    """Decode a single immutable hourly snapshot, in bounded batches."""
    try:
        if data is None:
            _check_memory(path)
            data = _bytes(Path(path))
        data = _parquet(path, data)
        require(data[:4] == data[-4:] == b"PAR1", f"{path}: invalid Parquet signature")
        import pyarrow as pa
        import pyarrow.compute as pc
        import pyarrow.parquet as pq

        pa.set_cpu_count(1)
        pa.set_io_thread_count(1)
        i, s = pa.int64(), pa.string()
        fields = [("received_time", i), ("event_time", i), ("symbol", s), ("trade_id", i),
                  ("price", s), ("quantity", s), ("trade_time", i), ("is_buyer_maker", pa.bool_()),
                  ("order_type", s)]
        with pq.ParquetFile(pa.BufferReader(data), memory_map=False, pre_buffer=False,
                            page_checksum_verification=True) as source:
            schema, tags = source.schema_arrow, source.metadata.metadata or {}
            require(set(tags) <= {b"ARROW:schema"}, f"{path}: unexpected metadata")
            require([(f.name, f.type) for f in schema] == fields, f"{path}: wrong schema")
            if tags:
                decoded = b64decode(tags[b"ARROW:schema"], validate=True)
                embedded = pa.ipc.read_schema(pa.BufferReader(decoded))
                require(schema.equals(embedded), f"{path}: wrong embedded schema")
                require(not (embedded.metadata or any(f.metadata for f in embedded)), f"{path}: metadata")
            require(not (schema.metadata or any(f.metadata for f in schema)), f"{path}: unexpected metadata")
            _chunks(source, len(data) - 8 - source.metadata.serialized_size, path)
            batches = source.iter_batches(batch_size=65536, use_threads=False)
            batch = None
            for i in range(source.num_row_groups):
                group = source.metadata.row_group(i)
                remaining, actual = group.num_rows, {}
                while remaining:
                    if batch is None or offset == batch.num_rows:
                        _check_memory(path)
                        batch, offset = next(batches), 0
                        require(batch.num_rows, f"{path}: empty batch")
                    part = batch.slice(offset, remaining)
                    offset += part.num_rows
                    remaining -= part.num_rows
                    for j, column in enumerate(part.columns):
                        name, stats = fields[j][0], group.column(j).statistics
                        require(not column.null_count, f"{path}: null in {name}")
                        if stats and stats.has_min_max:
                            bounds = pc.min_max(column).as_py()
                            low, high = bounds["min"], bounds["max"]
                            if j in actual:
                                low, high = min(low, actual[j][0]), max(high, actual[j][1])
                            actual[j] = low, high
                            if not remaining:
                                require(actual[j] == (stats.min, stats.max), f"{path}: wrong extremes for {name}")
                    yield from zip(*(col.to_pylist() for col in part.columns), strict=True)
            require(batch is None or offset == batch.num_rows, f"{path}: invalid batch size")
    except ResearchError:
        raise
    except Exception as exc:
        raise ResearchError(f"{path}: cannot read Parquet ({type(exc).__name__})") from exc


def _bar(start, o, h, l, c, v):
    return MinuteBar(f"BTCUSDT:1m:{start}", "BTCUSDT", "last", start, o, h, l, c, v, True)


def _midnight(day):
    return (day - date(1970, 1, 1)).days * 24 * _HOUR


def _build(raw, first, end):
    lo, stop = _midnight(first), _midnight(end)
    previous = first_id = start = None
    last_time = latest = count = 0
    rows, sources = {}, {}
    # The receipt column is signed int64 nanoseconds. There is no latency deadline.
    for hour in range(-1, ((2**63 - 1) // _NS - lo) // _HOUR + 1):
        day = first + timedelta(days=hour // 24)
        path = raw / "binance_futures" / str(day) / f"{hour % 24:02}" / "BTCUSDT_trades.parquet"
        lower = (lo + hour * _HOUR) * _NS
        upper = min(2**63, lower + _HOUR * _NS)
        _check_memory(path)
        begin = number = None
        try:
            data = _bytes(path)
            for receipt, event, symbol, number, price, qty, execution, maker, kind in read_trades(path, data):
                require(type(number) is int and 0 < number < 2**63
                        and (previous is None or number == previous + 1),
                        "nonconsecutive trade number")
                require(type(receipt) is int and type(event) is int and type(execution) is int
                        and type(maker) is bool and type(symbol) is str and symbol == "BTCUSDT",
                        "wrong value type or symbol")
                require(lower <= receipt < upper and _EARLIEST <= execution <= event
                        and execution >= last_time and execution * _NS < receipt
                        and event * _NS <= receipt, "invalid trade times")
                require(type(price) is str and _PRICE(price) and type(qty) is str and _QUANTITY(qty),
                        "invalid price or quantity")
                require(type(kind) is str and kind in ("MARKET", "INSURANCE_FUND", "NA"), "unknown trade type")
                if kind == "MARKET":
                    p, q = Decimal(price), Decimal(qty)
                    require(p and q, "zero market price or quantity")
                if begin is None:
                    begin, first_exec = number, execution
                previous, last_time = number, execution
                if receipt > latest:
                    latest = receipt
                if start is None:
                    # No proof of the beginning of the first execution minute.
                    left = start = execution - execution % MINUTE + MINUTE
                if execution < start:
                    continue
                if execution >= start + MINUTE:
                    if count:
                        rows[start] = _Row(_bar(start, o, h, l, c, volume), (latest + _NS - 1) // _NS,
                                           count, first_id, number - 1)
                    start = execution - execution % MINUTE
                    count, first_id = 0, None
                if first_id is None:
                    first_id = number
                if kind != "MARKET":
                    continue
                if not count:
                    o = h = l = p
                    volume = q
                else:
                    if p > h:
                        h = p
                    if p < l:
                        l = p
                    volume += q
                c = p
                count += 1
            require(number is not None, "empty hour")
            sources[lower // _NS] = (sha256(data).hexdigest(), begin, number, first_exec, last_time)
            del data
            if last_time >= stop:
                return rows, left, start, sources  # [left, start) includes gaps and special-only minutes.
        except (OSError, ValueError, DecimalException) as exc:
            raise ResearchError(f"{path}, trade {number}: {exc}") from exc
    raise ResearchError("no proof within the receipt timestamp range")


def _line(row):
    # One canonical scale per step. The source patterns permit only zeros beyond it.
    b = row.bar
    return (f"{b.start},{b.open:.1f},{b.high:.1f},{b.low:.1f},{b.close:.1f},{b.volume:.3f},"
            f"{row.trades},{row.first},{row.last},{row.at}\n").encode("ascii")


def _connect(left, right, path, *, border=False):
    adjacent = left.bar.end == right.bar.start
    linked = left.last + 1 == right.first if adjacent else border and left.last < right.first
    require(linked and left.at <= right.at,
            f"{path}, trade {right.first}: discontinuity in minutes, numbers or availability")


def _agree(known, incoming, path):
    for t, source in incoming.items():
        require(known.setdefault(t, source) == source, f"{path}: conflicting source {t}")


def _coverage(rows, sources, path):
    # A receipt rounded to the hour can be on either side of the file boundary.
    hours = list(sources)
    ends = [s[2] for s in sources.values()]
    require(hours and hours[0] == next(iter(rows)) - _HOUR, f"{path}: missing initial source")
    for r in rows.values():
        f, p = bisect_left(ends, r.first), bisect_left(ends, r.last + 1)
        require(p < len(hours) and hours[f] + _HOUR > r.bar.start
                and hours[p] <= r.at <= hours[p] + _HOUR,
                f"{path}, trade {r.first}: impossible source or proof time")
    require(p == len(hours) - 1, f"{path}: extra source after final proof")


def _footer(digest):
    return f"sha256,{digest.hexdigest()}\n".encode("ascii")


def _read(path, day):
    rows, sources = {}, {}
    lo = _midnight(day)
    hi = lo + monthrange(day.year, day.month)[1] * 24 * _HOUR
    number = None
    try:
        size = _size(path, 16)
        _check_memory(path)
        with path.open("rb") as f, localcontext(ARITHMETIC):
            require(f.readline(256) == _HEADER, "wrong header")
            digest = sha256(_HEADER)
            footer_size = len(_footer(digest))
            remaining = size - len(_HEADER) - footer_size
            while remaining > 0:
                if rows and not sources and len(rows) % 1440 == 0 and f.peek(1)[:1] != b"s":
                    _check_memory(path)
                line = f.readline(256)
                remaining -= len(line)
                digest.update(line)
                if line.startswith(b"source,"):
                    match = re.fullmatch(rb"source,([1-9][0-9]{12}),([0-9a-f]{64}),"
                                         rb"([1-9][0-9]{0,18}),([1-9][0-9]{0,18}),"
                                         rb"([1-9][0-9]{12}),([1-9][0-9]{12})\n", line)
                    require(rows and match, "invalid source line")
                    hour, a, b = int(match[1]), int(match[3]), int(match[4])
                    require(hour == next(iter(rows)) + (len(sources) - 1) * _HOUR
                            and a <= b < 2**63 and (not sources or sources[hour - _HOUR][2] + 1 == a),
                            "invalid source order or trade numbers")
                    first_exec, last_exec = int(match[5]), int(match[6])
                    require(_EARLIEST <= first_exec <= last_exec < hour + _HOUR, "invalid source execution times")
                    sources[hour] = match[2].decode("ascii"), a, b, first_exec, last_exec
                    continue
                require(not sources, "unexpected bytes after sources")
                t, o, h, l, c, v, n, number, last, at = line.decode("ascii").split(",")
                b = _bar(int(t), *map(Decimal, (o, h, l, c, v)))
                row = _Row(b, int(at), int(n), int(number), int(last))
                # A non-flat candle needs both endpoints and each extremum they did not reach.
                minimum = 1 if b.low == b.high else (2 + (b.high > max(b.open, b.close))
                                                      + (b.low < min(b.open, b.close)))
                require(lo <= b.start < hi and b.start > _EARLIEST and b.end < row.at <= (2**63 - 1) // _NS + 1
                        and minimum <= row.trades <= row.last - row.first + 1
                        and 2 <= row.first <= row.last <= 2**63 - 2 and b.high < 10**15
                        and row.trades * Decimal(".001") <= b.volume <= row.trades * Decimal("999999999999999.999")
                        and _line(row) == line, "invalid minute or noncanonical CSV")
                if rows:
                    _connect(previous, row, path)
                else:
                    require(b.start % (24 * _HOUR) == 0, "partial first day")
                rows[b.start] = previous = row
            require(remaining == 0 and f.read(footer_size + 1) == _footer(digest), "invalid sha256 footer")
            require(rows and previous.bar.end % (24 * _HOUR) == 0, "empty or partial final day")
            _coverage(rows, sources, path)
    except (OSError, ValueError, DecimalException) as exc:
        raise ResearchError(f"{path}, trade {number}: {exc}") from exc
    return rows, sources


def _encoded(path, rows, sources):
    digest = sha256(_HEADER)
    yield _HEADER
    for i, row in enumerate(rows):
        if i % 1440 == 0:
            _check_memory(path)
        line = _line(row)
        digest.update(line)
        yield line
    for hour, (checksum, first, last, first_exec, last_exec) in sources.items():
        line = f"source,{hour},{checksum},{first},{last},{first_exec},{last_exec}\n".encode("ascii")
        digest.update(line)
        yield line
    yield _footer(digest)


def _write(path, rows, sources):
    try:
        temp = path.with_suffix(f".{token_hex(16)}.tmp")
        path.parent.mkdir(parents=True, exist_ok=True)
        writer = temp.open("xb")
        try:
            with writer as f:
                for line in _encoded(temp, rows, sources):
                    f.write(line)
                f.flush()
                os.fsync(f.fileno())
            _size(temp, 16)
            with temp.open("rb") as f:
                for line in _encoded(temp, rows, sources):
                    require(f.readline(256) == line, f"{temp}: write mismatch")
                require(not f.read(1), f"{temp}: unexpected bytes")
            _check_memory(path)
            os.replace(temp, path)
            temp = None
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
    except OSError as exc:
        raise ResearchError(f"{path}: {exc}") from exc


def _folder(folder):
    try:
        path = Path(folder).resolve()
        inside = any(p.exists() and p.samefile(_ROOT) for p in (path, *path.parents))
    except (OSError, TypeError, ValueError, RuntimeError) as exc:
        raise ResearchError(f"invalid folder: {exc}") from exc
    require(not inside, f"{path}: folder inside repository")
    return path


def _dates(first, end):
    try:
        first, end = (date.fromisoformat(d) if type(d) is str else d for d in (first, end))
    except ValueError as exc:
        raise ResearchError("invalid UTC date") from exc
    require(type(first) is date and type(end) is date and 2019 <= first.year and first < end
            and end.year <= 2262, "invalid day range")
    return first, end


def _months(folder):
    try:
        files = {}
        for p in folder.iterdir():
            match = re.fullmatch(r"BTCUSDT-1m-([0-9]{4}-[0-9]{2})\.csv", p.name, re.I)
            if match:
                require(stat.S_ISREG(p.lstat().st_mode), f"{p}: expected regular month file")
                files[p] = date.fromisoformat(match[1] + "-01")
        return files
    except (ValueError, OSError) as exc:
        raise ResearchError(f"{folder}: {exc}") from exc


def _history(folder, first, end, timeframe=None, build=None):
    lo, hi = _midnight(first), _midnight(end)
    target = folder / f"BTCUSDT-1m-{first:%Y-%m}.csv"
    files = _months(folder) if folder.exists() else {}
    previous, shared, result, count = None, {}, [], 0
    if build:
        new, left, right, incoming = build
        files.setdefault(target, None)
    for path, day in sorted(files.items()):
        rows, sources = _read(path, day) if day else ({}, {})
        if build:
            for t, r in rows.items():
                if left <= t < right:
                    require(new.get(t) == r, f"{path}, trade {r.first}: conflicting minute {t}")
            if path == target:
                size, market, special = len(rows), 0, 0
                for t in range(lo, hi, MINUTE):
                    require(t in new, f"{path}: no market trade at {t}")
                    r = rows[t] = new[t]
                    market += r.trades
                    special += r.last - r.first + 1 - r.trades
                merged = rows = dict(sorted(rows.items()))
                for a, b in pairwise(rows.values()):
                    _connect(a, b, path)
                evidence = dict(sorted((sources | incoming).items()))
        else:
            minutes = [(r.bar, r.at) for t, r in rows.items() if lo <= t < hi]
            count += len(minutes)
            if minutes:
                result.extend(minutes if timeframe is None else
                              aggregate(minutes, contract="BTCUSDT", basis="last", timeframe=timeframe))
            del minutes
        if previous:
            _connect(previous, next(iter(rows.values())), path, border=True)
        previous = next(reversed(rows.values()))
        _agree(shared, sources, path)
        del rows
    if build:
        _agree(shared, incoming, target)
    require(len({s[0] for s in shared.values()}) == len(shared), f"{folder}: duplicate source digest")
    for a, b in pairwise(sorted(shared)):
        last, start = shared[a][2], shared[b][1]
        require(last < start and (b != a + _HOUR or last + 1 == start),
                f"{folder}, trade {start}: source discontinuity at {b}")
        require(shared[a][4] <= shared[b][3], f"{folder}, trade {start}: source execution fell at {b}")
    if not build:
        require(count == (hi - lo) // MINUTE, f"{target}: missing minutes")
        return tuple(result)
    _coverage(merged, evidence, target)
    written = len(merged) != size
    if written:
        _write(target, merged.values(), evidence)
    return Summary(target, (hi - lo) // MINUTE, market, special, written)


def import_days(raw, out, first, end):
    first, end = _dates(first, end)
    raw, out = _folder(raw), _folder(out)
    require(first.replace(day=1) == (end - _DAY).replace(day=1), "import crosses month")
    with localcontext(ARITHMETIC):
        return _history(out, first, end, build=_build(raw, first, end))


def load_minutes(folder, first, end):
    first, end = _dates(first, end)
    require(end - first <= 100 * _DAY, "load_minutes exceeds 100 days")
    return _history(_folder(folder), first, end)


def load_candles(folder, first, end, timeframe):
    require(type(timeframe) is str, "expected timeframe")
    return _history(_folder(folder), *_dates(first, end), timeframe)


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    try:
        require(len(args) == 4, "expected RAW OUT FIRST END")
        result = import_days(*args)
    except ResearchError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"{result.path}: {result.minutes} minutes, {result.market_trades} market, "
          f"{result.special_trades} special, written={result.written}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
