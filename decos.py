import time
import threading
import functools
from collections import deque

def rate_limited(
    max_calls: int, period: float, *, cache_errors: bool = True, wait_for_in_flight: bool = False,
):
    """
    Decorator that allows up to max_calls per period (seconds),
    caching and returning the last successful result in between bursts,
    separately for each distinct (args, kwargs) combination.

    Set cache_errors=False to allow retrying a failed call within the period.
    Set wait_for_in_flight=True to wait on calls with the same arguments.
    """
    state: dict = {}  # maps (args, sorted(kwargs)) -> {'times': deque, 'cache': result, 'last_seen': float}
    in_flight: set = set()
    condition = threading.Condition()

    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            # build a hashable key for this call
            key = (args, tuple(sorted(kwargs.items())))
            with condition:
                if wait_for_in_flight:
                    condition.wait_for(lambda: key not in in_flight)
                now = time.time()

                # Drop stale entries while retaining records still being used by a call.
                stale_keys = [k for k, r in state.items()
                              if k != key and k not in in_flight and now - r['last_seen'] > period]
                for k in stale_keys:
                    del state[k]

                if key not in state:
                    state[key] = {'times': deque(), 'cache': None, 'error': None, 'last_seen': now}

                record = state[key]
                record['last_seen'] = now
                times: deque[float] = record['times']

                while times and now - times[0] > period:
                    times.popleft()

                if len(times) >= max_calls:
                    if record['error'] is not None:
                        raise record['error']
                    return record['cache']

                times.append(now)
                if wait_for_in_flight:
                    in_flight.add(key)

            try:
                result = func(*args, **kwargs)
            except Exception as exc:
                with condition:
                    if cache_errors:
                        record['error'] = exc
                    elif now in times:
                        times.remove(now)
                raise
            else:
                with condition:
                    record['cache'] = result
                    record['error'] = None
                return result
            finally:
                if wait_for_in_flight:
                    with condition:
                        in_flight.remove(key)
                        condition.notify_all()
        return wrapper
    return decorator

def debounce(wait_seconds):
    """
    Postpone a function’s execution until wait_seconds have elapsed since
    the last call.  If the first arg has a .root, use root.after/after_cancel
    so the callback won’t fire after the window is closed.
    """
    def decorator(fn):
        @functools.wraps(fn)
        def wrapped(*args, **kwargs):
            self = args[0] if args else None
            root = getattr(self, 'root', None)
            # use a unique attr per instance+method:
            after_attr = f'__debounce_after_id_{fn.__name__}'
            if root and hasattr(root, 'after'):
                # cancel previous
                prev = getattr(self, after_attr, None)
                if prev:
                    try:
                        root.after_cancel(prev)
                    except Exception:
                        pass
                # schedule new
                handle = root.after(int(wait_seconds * 1000), lambda: fn(*args, **kwargs))
                setattr(self, after_attr, handle)
            else:
                # fallback to threading.Timer
                timer_attr = f'__debounce_timer_{fn.__name__}'
                prev_timer = getattr(self, timer_attr, None)
                if prev_timer:
                    prev_timer.cancel()
                t = threading.Timer(wait_seconds, lambda: fn(*args, **kwargs))
                setattr(self, timer_attr, t)
                t.start()
        return wrapped
    return decorator