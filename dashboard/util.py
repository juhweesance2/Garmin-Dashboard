from datetime import date, datetime, timedelta

MI_PER_M = 1 / 1609.344
FT_PER_M = 3.28084


FAILS = {}


def safe_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except Exception as e:  # every Garmin endpoint is best-effort
        name = getattr(fn, "__name__", str(fn))
        FAILS[name] = FAILS.get(name, 0) + 1
        if FAILS[name] <= 2:  # don't flood the Action log
            print(f"  ! {name} failed: {type(e).__name__}: {str(e)[:120]}")
        return None


def safe_method(obj, name, *args, **kwargs):
    fn = getattr(obj, name, None)
    return safe_call(fn, *args, **kwargs) if fn else None


def dig(d, *keys, default=None):
    cur = d
    try:
        for k in keys:
            cur = cur[k]
        return default if cur is None else cur
    except Exception:
        return default


def num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def d_iso(d):
    return d.isoformat() if isinstance(d, (date, datetime)) else str(d)


def parse_date(s):
    try:
        return datetime.strptime(str(s)[:10], "%Y-%m-%d").date()
    except Exception:
        return None


def week_start(d):
    return d - timedelta(days=d.weekday())


def daterange(start, end):
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def mean(xs):
    xs = [x for x in xs if num(x) is not None]
    return sum(xs) / len(xs) if xs else None


def rnd(v, n=1):
    return round(v, n) if num(v) is not None else None
