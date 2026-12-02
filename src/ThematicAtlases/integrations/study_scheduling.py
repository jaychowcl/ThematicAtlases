"""Admission for the opt-in, single-process two-study conversion pilot."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path

from meta_standards_converter.metadata.species import fingerprint

GIB = 2**30
MAX_FAMILY_SAMPLES = 128


def family_samples(decision):
    members = decision.get('members') or {}
    if (decision.get('policy') != 1 or decision.get('disposition') != 'continue'
            or not members or decision.get('source_sha256') != fingerprint(members)):
        return None
    total = 0
    for member in members.values():
        packages = member.get('packages')
        if not packages or set(member.get('links', ())) - members.keys():
            return None
        for package in packages:
            samples = package.get('samples')
            if (not package.get('complete') or not package.get('source_sha256')
                    or type(samples) is not int or samples <= 0):
                return None
            total += samples
        sdrf = member.get('sdrf')
        if sdrf:
            if not sdrf.get('complete'):
                return None
            total = max(total, sdrf['rows'])
    return total


def memory_headroom():
    """Reread process-wide headroom, including the reviewer and cgroup ancestors."""
    root = Path('/sys/fs/cgroup')
    try:
        line = next(s for s in Path('/proc/meminfo').read_text().splitlines() if s.startswith('MemAvailable:'))
        available = int(line.split()[1]) * 1024
        group = next(s[3:] for s in Path('/proc/self/cgroup').read_text().splitlines() if s.startswith('0::'))
        directory = (root / group.lstrip('/')).resolve()
        if not directory.is_relative_to(root) or not directory.exists():
            return 0
        while directory.is_relative_to(root):
            limit = directory / 'memory.max'
            if limit.is_file():
                ceiling = limit.read_text().strip()
                if ceiling != 'max':
                    available = min(available, int(ceiling) - int((directory/'memory.current').read_text()))
            directory = directory.parent
        return max(0, available)
    except (OSError, StopIteration, ValueError):
        return 0


def can_pair(first, second, headroom):
    if any(size is None or not 0 < size <= MAX_FAMILY_SAMPLES for size in (first, second)):
        return False
    # Pilot admission budget, with headroom reserved for the reviewer and kernel.
    return headroom >= 3 * GIB + 2 * (2 * GIB) + (first + second) * 12 * 2**20


def ordered_studies(records, run, size, available=memory_headroom):
    rows = list(records)
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix='atlas-study') as workers:
        i = 0
        while i < len(rows):
            if i + 1 < len(rows) and can_pair(size(rows[i]), size(rows[i + 1]), available()):
                pair = [workers.submit(copy_context().run, run, j, rows[j]) for j in (i, i+1)]
                for completed in pair:
                    yield completed.result()
                i += 2
            else:
                yield run(i, rows[i])
                i += 1
