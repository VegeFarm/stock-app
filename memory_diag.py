"""Best-effort metrics only; never log input content or environment values."""
from functools import wraps
from pathlib import Path
from time import perf_counter
import sys
try:
    import resource
except ImportError:
    resource = None


def _number(path):
    try:
        return int(Path(path).read_text().strip())
    except (OSError, ValueError):
        return None


def _snapshot():
    rss = None
    try:
        for line in Path('/proc/self/status').read_text().splitlines():
            if line.startswith('VmRSS:'):
                rss = int(line.split()[1]) * 1024
                break
    except (OSError, ValueError, IndexError):
        pass
    peak = None
    if resource is not None:
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == 'darwin' else 1024)
    return rss, peak, _number('/sys/fs/cgroup/memory.current'), _number('/sys/fs/cgroup/memory.max'), _number('/sys/fs/cgroup/memory.peak')


def measured(label):
    def decorate(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            try:
                before = _snapshot()
            except Exception:
                before = (None,)*5
            start = perf_counter()
            try:
                return fn(*args, **kwargs)
            finally:
                try:
                    rss, peak, cg, limit, cgpeak = _snapshot()
                    print(f'[MEM] {label} elapsed_ms={(perf_counter()-start)*1000:.1f} rss_before={before[0]} rss_after={rss} process_peak={peak} cgroup_current={cg} cgroup_limit={limit} cgroup_peak={cgpeak}', flush=True)
                except Exception:
                    pass
        return wrapped
    return decorate
