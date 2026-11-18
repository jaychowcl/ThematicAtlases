"""Sample process-tree resources without adding overlapping stage totals."""
from contextvars import ContextVar
import os
import threading
import time

_active_phase = ContextVar('myositis_measurement_phase', default=None)


class ProcessTreeSample:
    """CPU deltas and simultaneous RSS; short-lived children may evade sampling."""
    def __init__(self, interval=.25):
        import psutil
        self.psutil = psutil
        self.process = psutil.Process(os.getpid())
        self.interval = interval
        self.baseline = {}
        self.last = {}
        self.peak = 0
        self.samples = 0
        self.done = threading.Event()
        self.sample(initial=True)
        self.thread = threading.Thread(target=self._run, name='benchmark-resources', daemon=True)

    def sample(self, initial=False):
        rss = 0
        for process in [self.process, *self.process.children(recursive=True)]:
            try:
                key = (process.pid, process.create_time())
                cpu = process.cpu_times()
                total = cpu.user + cpu.system
                self.baseline.setdefault(key, total if initial else 0.0)
                self.last[key] = total
                rss += process.memory_info().rss
            except (self.psutil.NoSuchProcess, self.psutil.AccessDenied):
                continue
        self.samples += 1
        self.peak = max(self.peak, rss)

    def _run(self):
        while not self.done.wait(self.interval):
            self.sample()

    def start(self):
        self.thread.start()

    def finish(self):
        self.done.set()
        self.thread.join()
        self.sample()
        return {'process_tree_cpu_seconds': sum(max(0, value-self.baseline[key]) for key,value in self.last.items()),
                'process_tree_sampled_peak_rss_mib': self.peak / 2**20,
                'resource_samples': self.samples, 'sampling_interval_seconds': self.interval,
                'resource_scope': 'parent and observed descendants; summed RSS may double-count shared pages; short-lived children and memory spikes between samples may be missed'}
