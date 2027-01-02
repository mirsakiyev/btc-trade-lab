"""Private UTC minutes and boundary evidence for offline signal screening."""

import ctypes
import io
import os
import re
import sys
from array import array
from bisect import bisect_right
from collections import Counter
from contextlib import suppress
from datetime import date
from decimal import Decimal, localcontext
from hashlib import sha256
from pathlib import Path
from typing import NamedTuple

from btclab import gap_screening as gs, signal_report as sr, trade_import as ti
from btclab.candles import _MINUTES
from btclab.ledger.money import ARITHMETIC
from btclab.research.records import MINUTE, ResearchError, require
from btclab.trade_import import _EARLIEST, _HOUR, _NS, _PRICE, _QUANTITY


_DAY = 24 * _HOUR
_LIMIT = 64 << 20
_TOO_LARGE = "store size exceeds 64 MiB"
_INVALID = "invalid minute store"
_DIGEST = "store digest mismatch"
_EXISTS = "store already exists"
_NO_FOLDER = "store folder does not exist"
_NOT_ROOT = "not started in the repository root"
_LOCATION = "cannot determine store location"
_WRITE_DIGEST = "cannot write store digest"
_USAGE = "expected RAW RECORD FIRST END STORE"
_REPORT_USAGE = "expected STORE SHA256"
_HEADER = "btclab-minutes,1,BTCUSDT,last"
_HEX = re.compile("[0-9a-f]{64}").fullmatch
_PRICE_FIELD = re.compile(r"(?:0|[1-9][0-9]{0,14})\.[0-9][1-9]?").fullmatch
_VOLUME_FIELD = re.compile(r"(?:0|[1-9][0-9]{0,33})\.[0-9]{3}").fullmatch


class _Minute(NamedTuple):
    start: int
    state: str
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal | None
    volume: Decimal | None
    first: int | None
    last: int | None
    boundary: int
    receipt_ns: int
    available_at: int
    exceptions: int


class _Store(NamedTuple):
    first: date
    end: date
    rows: tuple[_Minute, ...]
    affected: bytes
    market: bytes
    # Ordered numbers immediately after gaps. Their ranks identify unbroken runs.
    after: array
    gaps: Counter
    absent: Counter
    exception_used: bool
    price_hours: Counter


class _Interval(NamedTuple):
    mark: gs._Mark
    state: str
    available_at: int
    observed_volume: Decimal | None

    @property
    def volume_complete(self):
        return self.state == "observed"


def _state(market, affected):
    if market:
        return "incomplete" if affected else "observed"
    return "unverified" if affected else "empty"


def _dates(first, end):
    first, end = ti._dates(first, end)
    require((end - first).days <= 100, "period exceeds 100 days")
    return first, end


def _append(buffer, data):
    require(buffer.tell() + len(data) <= _LIMIT, _TOO_LARGE)
    buffer.write(data)


def _observe(hours, first, end):
    """Adapt 1.36A's five-minute pass to keep minute prices and actual trade numbers."""
    lo, stop = ti._midnight(first), ti._midnight(end)
    affected = bytearray((stop - lo) // MINUTE)
    rows, used = [], []
    # Keep even dense discontinuities as bounded output bytes, not objects per trade.
    gaps = io.BytesIO()
    anomaly = None
    price_hours = Counter()
    previous = first_id = last_id = None
    last_time = latest = exceptions = 0
    boundary = lo + MINUTE
    o = h = l = c = volume = None
    for hour, path, digest in hours:
        lower, upper = hour * _NS, min(2**63, (hour + _HOUR) * _NS)
        data = gs._snapshot(path, digest)
        number = None
        for receipt, event, symbol, number, price, qty, execution, maker, kind in ti.read_trades(path, data):
            require(type(number) is int and 0 < number < 2**63
                    and (previous is None or number > previous), "invalid or nonincreasing trade number")
            require(type(receipt) is int and type(event) is int and type(execution) is int
                    and type(maker) is bool and type(symbol) is str and symbol == "BTCUSDT",
                    "wrong value type or symbol")
            require(lower <= receipt < upper and execution >= _EARLIEST and execution >= last_time
                    and execution * _NS < receipt and event * _NS <= receipt, "invalid trade times")
            if execution > event:
                require(hour == gs._EXCEPTION_HOUR and anomaly is None and execution == event + 1
                        and gs._EXCEPTION_DAY <= event and execution < gs._EXCEPTION_DAY + _DAY,
                        "invalid trade times")
                anomaly = f"time,{hour},{event},{execution}\n"
                gs._affect(affected, lo, event, execution)
            require(type(price) is str and type(qty) is str and _QUANTITY(qty), "invalid price or quantity")
            exceptional = not _PRICE(price)
            if exceptional:
                require(type(kind) is str and kind == "MARKET" and gs._PRICE_DAY <= hour < gs._PRICE_DAY + _DAY
                        and execution >= gs._PRICE_DAY and gs._EXCEPTION_PRICE(price), "invalid price or quantity")
                price_hours[hour] += 1
                require(len(price_hours) <= 3 and price_hours.total() <= 44, "invalid price or quantity")
            require(type(kind) is str and kind in ("MARKET", "INSURANCE_FUND", "NA"), "unknown trade type")
            if kind == "MARKET":
                # The accepted patterns allow only trailing zeros beyond these widths.
                if len(price) > 18:
                    price = price.rstrip("0")
                p, q = Decimal(price), Decimal(qty[:19])
                require(p and q, "zero market price or quantity")

            if previous is not None and number != previous + 1 and last_time < stop and execution >= lo:
                _append(gaps, f"gap,{previous},{number},{last_time},{execution}\n".encode("ascii"))
                gs._affect(affected, lo, last_time, execution)
            previous, last_time = number, execution
            if receipt > latest:
                latest = receipt
            while execution >= boundary and boundary <= stop:
                fields = ",,,,,,"
                if first_id is not None:
                    prices = ",".join(map(str, map(gs._candle_price, (o, h, l, c))))
                    fields = f"{prices},{volume:.3f},{first_id},{last_id}"
                at = (latest + _NS - 1) // _NS
                rows.append((first_id is not None, f"{fields},{number},{receipt},{at},{exceptions}\n"))
                boundary += MINUTE
                first_id = last_id = o = h = l = c = volume = None
                exceptions = 0
            if kind != "MARKET" or execution < lo or execution >= stop:
                continue
            if exceptional:
                exceptions += 1
            if first_id is None:
                first_id = number
                o = h = l = p
                volume = q
            else:
                if p > h:
                    h = p
                if p < l:
                    l = p
                volume += q
            c, last_id = p, number
        require(number is not None, "empty hour")
        del data, price, qty
        used.append((hour, path, digest))
        require(len(used) * 86 <= _LIMIT, _TOO_LARGE)
        if last_time >= stop:
            break

    for _, path, digest in used:
        gs._snapshot(path, digest)

    # A later trade with the timestamp exception can still mark the preceding minute.
    output = io.BytesIO()
    _append(output, f"{_HEADER},{first},{end}\n".encode("ascii"))
    for i, ((market, fields), flag) in enumerate(zip(rows, affected, strict=True)):
        _append(output, f"{lo + i * MINUTE},{_state(market, flag)},{fields}".encode("ascii"))
    _append(output, gaps.getvalue())
    if anomaly:
        _append(output, anomaly.encode("ascii"))
    for hour, count in price_hours.items():
        _append(output, f"price,{hour},{count}\n".encode("ascii"))
    for hour, _, digest in used:
        _append(output, f"source,{hour},".encode("ascii") + digest + b"\n")
    return output.getvalue()


def _build(raw, record, first, end):
    first, end = _dates(first, end)
    raw, record = ti._folder(raw), ti._folder(record)
    with localcontext(ARITHMETIC):
        return _observe(gs._hours(raw, gs._entries(record), first), first, end)


def _snapshot(path):
    ti._check_memory(path)
    size = ti._size(path, 64)
    with path.open("rb") as stream:
        data = stream.read(size + 1)
    require(len(data) == size, "store size changed")
    return data


def _repository(held=None):
    """Hold the original root as the Windows working directory for the whole build."""
    try:
        require(os.name == "nt", _NOT_ROOT)
        root = os.fspath(ti._ROOT)
        if held is None:
            held = os.stat(os.getcwd())
            require(os.path.samestat(held, os.stat(root)), _NOT_ROOT)
            # A junction in the startup path may now point at a different directory.
            require(os.path.realpath(root, strict=True) == root, _NOT_ROOT)
            os.chdir(root)
        require(os.getcwd() == root and os.path.realpath(root, strict=True) == root
                and os.path.samestat(held, os.stat(root)), _NOT_ROOT)
        return held
    except Exception:
        raise ResearchError(_NOT_ROOT) from None


def _store_location(stream):
    """Check the normalized Windows path of the open file, including junction targets."""
    try:
        import msvcrt

        handle = ctypes.c_void_p(msvcrt.get_osfhandle(stream.fileno()))
        buffer = ctypes.create_unicode_buffer(32768)
        length = ctypes.windll.kernel32.GetFinalPathNameByHandleW(handle, buffer, len(buffer), 0)
        require(0 < length < len(buffer), _LOCATION)
        location = Path(buffer.value)
        require(location.is_absolute() and location.name, _LOCATION)
        # As in ti._folder, compare identities. Every ancestor must be accessible.
        inside = any(parent.samefile(ti._ROOT) for parent in location.parents)
    except Exception:
        raise ResearchError(_LOCATION) from None
    require(not inside, "folder inside repository")
    return location


def _publish(args):
    require(len(args) == 5, _USAGE)
    held = _repository()
    target = Path(args[4])
    path = ti._folder(target.parent) / target.name
    require(path.parent.is_dir(), _NO_FOLDER)
    try:
        os.lstat(path)
    except FileNotFoundError:
        pass
    else:
        raise ResearchError(_EXISTS)

    data = _build(*args[:4])
    ti._check_memory(path)
    require(len(data) <= _LIMIT, _TOO_LARGE)
    ti._folder(path.parent)
    _repository(held)
    # One exclusive, unbuffered file. Closing cannot replay a failed write.
    try:
        stream = io.FileIO(path, "x+")
    except FileExistsError:
        raise ResearchError(_EXISTS) from None
    try:
        location = _store_location(stream)
        require(stream.write(data) == len(data), "incomplete store write")
        stream.flush()
        os.fsync(stream.fileno())
        ti._check_memory(path)
        require(os.fstat(stream.fileno()).st_size <= _LIMIT, _TOO_LARGE)
        stream.seek(0)
        require(stream.read(len(data)) == data and stream.read(1) == b"", "store readback mismatch")
        require(_store_location(stream) == location, _LOCATION)
        output = sha256(data).hexdigest() + "\n"
        _repository(held)
        try:
            sr._write(sys.stdout, output)
        except Exception:
            raise ResearchError(_WRITE_DIGEST) from None
        stream.close()
    except Exception:
        with suppress(Exception):
            stream.truncate(0)
        with suppress(Exception):
            stream.close()
        raise


def _fields(stream):
    line = stream.readline(320)
    if not line:
        return ()
    require(line.endswith(b"\n"), _INVALID)
    return line[:-1].decode("ascii").split(",")


def _uint(value):
    require(0 < len(value) <= 19 and value.isdigit() and (len(value) == 1 or value[0] != "0"), _INVALID)
    n = int(value)
    require(n < 2**63, _INVALID)
    return n


def _minute(fields, start):
    t, state, o, h, l, c, v, a, b, boundary, receipt, at, count = fields
    boundary, receipt, at, count = map(_uint, (boundary, receipt, at, count))
    require(t == str(start) and boundary > 0 and (start + MINUTE) * _NS < receipt
            and receipt <= at * _NS and at <= (2**63 - 1) // _NS + 1 and count <= 44, _INVALID)
    if o:
        require(all(map(_PRICE_FIELD, (o, h, l, c))) and _VOLUME_FIELD(v), _INVALID)
        o, h, l, c, v = map(Decimal, (o, h, l, c, v))
        a, b = _uint(a), _uint(b)
        require(0 < a <= b < boundary and 0 < l <= min(o, c) <= max(o, c) <= h and v > 0, _INVALID)
        require(count or not any(p.same_quantum(gs._HUNDREDTH) for p in (o, h, l, c)), _INVALID)
        require(not count or gs._PRICE_DAY <= start < gs._PRICE_DAY + _DAY, _INVALID)
    else:
        require(not any((h, l, c, v, a, b, count)), _INVALID)
        o = h = l = c = v = a = b = None
    return _Minute(start, state, o, h, l, c, v, a, b, boundary, receipt, at, count)


def _parse(data):
    stream = io.BytesIO(data)
    header = _fields(stream)
    require(len(header) == 6, _INVALID)
    first, end = _dates(*header[-2:])
    require(",".join(header) == f"{_HEADER},{first},{end}", _INVALID)
    lo, stop = ti._midnight(first), ti._midnight(end)
    rows = tuple(_minute(_fields(stream), t) for t in range(lo, stop, MINUTE))
    affected = bytearray(len(rows))
    after = array("Q")
    gaps, absent = Counter(), Counter()
    fields = _fields(stream)
    previous, last_time = 0, _EARLIEST
    while fields and fields[0] == "gap":
        a, b, left, right = map(_uint, fields[1:])
        require(a > 0 and a >= previous and b > a + 1 and last_time <= left <= right
                and left < stop and right >= lo and right * _NS < 2**63 - 1, _INVALID)
        previous, last_time = b, right
        after.append(b)
        day = max(0, (left - lo) // _DAY)
        gaps[day] += 1
        absent[day] += b - a - 1
        gs._affect(affected, lo, left, right)
        fields = _fields(stream)

    # The final proof's receipt identifies the last file, even at an exact hour.
    last_hour = rows[-1].receipt_ns // (_HOUR * _NS) * _HOUR
    used = bool(fields and fields[0] == "time")
    if used:
        hour, event, execution = map(_uint, fields[1:])
        require(lo - _HOUR <= hour <= last_hour and hour == gs._EXCEPTION_HOUR
                and gs._EXCEPTION_DAY <= event and execution == event + 1 < hour + _HOUR, _INVALID)
        gs._affect(affected, lo, event, execution)
        fields = _fields(stream)
    price_hours = Counter()
    prior = lo - 2 * _HOUR
    while fields and fields[0] == "price":
        hour, count = map(_uint, fields[1:])
        require(prior < hour <= last_hour and hour % _HOUR == 0 and count > 0
                and gs._PRICE_DAY <= hour < gs._PRICE_DAY + _DAY, _INVALID)
        price_hours[hour] = count
        require(len(price_hours) <= 3 and price_hours.total() <= 44, _INVALID)
        prior = hour
        fields = _fields(stream)
    require(sum(r.exceptions for r in rows) <= price_hours.total(), _INVALID)
    for hour in range(lo - _HOUR, last_hour + _HOUR, _HOUR):
        require(len(fields) == 3 and fields[:2] == ["source", str(hour)] and _HEX(fields[2]), _INVALID)
        fields = _fields(stream)
    require(not fields, _INVALID)
    market = bytes(r.first is not None for r in rows)
    for i, row in enumerate(rows):
        require(row.state == _state(market[i], affected[i]), _INVALID)
    return _Store(first, end, rows, bytes(affected), market, after, gaps, absent, used, price_hours)


def _read(store, digest):
    data = _snapshot(ti._folder(store))
    require(type(digest) is str and sha256(data).hexdigest() == digest, _DIGEST)
    try:
        return _parse(data)
    except ValueError:
        raise ResearchError(_INVALID) from None


def _windows(store):
    """Supply the exact five-minute inputs of 1.36A from validated minute rows."""
    rows = store.rows

    def chain(number):
        return bisect_right(store.after, number)

    for i in range(0, len(rows), 5):
        boundary = rows[i + 4]
        trades = [r for r in rows[i:i+5] if r.first is not None]
        if trades:
            values = (trades[0].open, max(r.high for r in trades), min(r.low for r in trades),
                      trades[-1].close, sum(r.volume for r in trades),
                      chain(trades[0].first), chain(trades[-1].last))
        else:
            values = (None,) * 7
        yield gs._Window(*values, chain(boundary.boundary), boundary.receipt_ns, boundary.available_at)


def _candles(store, frame):
    require(frame in ("5m", "15m", "1h", "4h", "1d"), "unexpected timeframe")
    minutes = _MINUTES[frame]
    width = minutes // 5
    with localcontext(ARITHMETIC):
        windows = tuple(_windows(store))
        marks = gs._series(windows, store.rows[0].start, store.market, store.affected, frame, minutes)
        result = []
        for i, mark in enumerate(marks):
            j = (i + 1) * width
            state = _state(mark.candle is not None, mark.affected)
            volume = None
            if mark.candle is not None:
                volume = sum(w.volume for w in windows[j-width:j] if w.volume is not None)
            result.append(_Interval(mark, state, windows[j-1].available_at, volume))
        return tuple(result)


def _refusal(exc, building):
    if isinstance(exc, MemoryError) or isinstance(exc.__cause__, MemoryError):
        return "insufficient memory for minute store" if building else gs._MEMORY
    if isinstance(exc, OSError) or isinstance(exc.__cause__, OSError):
        return "cannot read inputs or write minute store" if building else "cannot read minute store"
    if isinstance(exc, ResearchError) and len(exc.args) == 1 and type(exc.args[0]) is str:
        for reason in (_USAGE, _REPORT_USAGE, _NOT_ROOT, _EXISTS, _NO_FOLDER, _WRITE_DIGEST, _DIGEST, _INVALID,
                       _TOO_LARGE, _LOCATION, "folder inside repository", "store size changed",
                       "incomplete store write", "store readback mismatch"):
            if exc.args[0] == reason:
                return reason
        if exc.args[0].endswith(": file size exceeds 64 MiB"):
            return _TOO_LARGE
        return gs._refusal(exc)
    return "cannot build minute store" if building else "cannot build signal report"


def _fail(failure, building, writing):
    try:
        reason = "cannot write signal report" if writing else _refusal(failure, building)
    except Exception:
        reason = "cannot determine reason for failure"
    try:
        sr._write(sys.stderr, reason + "\n")
    except Exception:
        pass
    return 1


def main(argv=None):
    try:
        _publish(sys.argv[1:] if argv is None else argv)
        return 0
    except Exception as exc:
        failure = exc
    return _fail(failure, True, False)


if __name__ == "__main__":
    sys.exit(main())
