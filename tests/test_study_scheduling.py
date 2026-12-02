from contextvars import ContextVar
import threading
import time

from ThematicAtlases.integrations import study_scheduling as jobs
from meta_standards_converter.metadata.species import fingerprint


def decision(samples, *, links=()):
    members = {'GSE1': {'packages': [{'samples': samples, 'complete': True, 'source_sha256': 'a' * 64}], 'links': list(links)}}
    return {'policy': 1, 'disposition': 'continue', 'members': members, 'source_sha256': fingerprint(members)}


def test_cost_requires_complete_hash_bound_family():
    assert jobs.family_samples(decision(20)) == 20
    assert jobs.family_samples(decision(20, links=['GSE2'])) is None
    changed = decision(20)
    changed['members']['GSE1']['packages'][0]['samples'] = 2
    assert jobs.family_samples(changed) is None
    assert jobs.family_samples({}) is None


def test_workers_order_context_and_exclusive_admission():
    label = ContextVar('label')
    label.set('trace')
    capacity = threading.Barrier(2, timeout=3)
    running, counts = set(), []
    lock = threading.Lock()
    def run(i, row):
        assert label.get() == 'trace'
        with lock:
            running.add(i)
            counts.append((i, len(running)))
        if i < 2:
            capacity.wait()
            if i == 0:
                time.sleep(0.02)
        with lock:
            running.remove(i)
        return [i]
    costs = [8, 12, None, 8000]
    rows = list(range(4))
    assert list(jobs.ordered_studies(rows, run, lambda i: costs[i], lambda: 15 * 2**30)) == [[0], [1], [2], [3]]
    assert (1, 2) in counts or (0, 2) in counts
    assert counts[-2:] == [(2, 1), (3, 1)]
    assert not jobs.can_pair(1, 1, 128 * 2**20)
