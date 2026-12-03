"""Admission for the opt-in, single-process two-study conversion pilot."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path

from meta_standards_converter.metadata.species import fingerprint

GIB = 2**30
MAX_FAMILY_SAMPLES = 128


def prefetch_geo(rows, store, collector, finished):
    """Stage one bounded archive while converting its predecessor; the real lookup owns evidence."""
    import logging
    import os
    import re
    from meta_standards_converter.runtime_contracts import get_resource_profile
    from meta_standards_converter.sources.geo import GEOWebFetcher
    from ThematicAtlases.runtime.conversion_scope import decision_for, is_exclusion, policy_taxon

    first, second = rows
    def convert(row):
        return collector.collect_accession_metadata(jsons=[row],metadata_repositories=['geo'],checkpoint_store=store)

    def stage():
        accession = str(second.get('datalink_id','')).upper()
        if (finished() or not re.fullmatch(r'GSE[0-9]+',accession) or memory_headroom()<7*GIB or
                os.environ.get('SCIENTIFIC_PROVIDER_SHARED_LIMITS')!='atlas' or not os.environ.get('MSC_GEO_ARCHIVE_CACHE')):
            return
        key = 'geo:'+accession
        with store.item_lock('metadata_conversion',key):
            taxon = policy_taxon(store)
            if (finished() or store.get('metadata_conversion',key,summary=True) or
                    is_exclusion(decision_for(store,key,taxon),taxon) or store.get_meta('geo_parse_source/'+accession)):
                return
            profile = get_resource_profile('standard')
            profile = profile.with_overrides({name:min(getattr(profile,name),limit) for name,limit in (
                ('max_compressed_archive_bytes',16*2**20),('max_xml_bytes',16*2**20),('max_expanded_archive_bytes',32*2**20))})
            try:
                GEOWebFetcher(resource_profile=profile).fetch_gse_root(accession,parser_limit=profile.max_xml_bytes)
            except Exception as exc:
                logging.getLogger(__name__).info('GEO prefetch deferred accession=%s reason=%s',accession,type(exc).__name__)
    with ThreadPoolExecutor(max_workers=1,thread_name_prefix='atlas-geo-prefetch') as worker:
        ahead=worker.submit(copy_context().run,stage)
        convert(first)
        ahead.result()
    if not finished():
        convert(second)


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


def screened_studies(records, prepare, run):
    """Screen an ordered pair serially and overlap only two resource-admitted conversions."""
    rows = list(records)
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix='atlas-study') as workers:
        index = 0
        while index < len(rows):
            row = rows[index]
            if index+1 >= len(rows) or not can_pair(1,MAX_FAMILY_SAMPLES,memory_headroom()):
                yield run(index,row,None)
                index += 1
                continue
            first, first_size = prepare(index,row)
            if not can_pair(first_size,MAX_FAMILY_SAMPLES,memory_headroom()):
                yield run(index,row,first)
                del first
                index += 1
                continue
            next_row = rows[index+1]
            second, second_size = prepare(index+1,next_row)
            if can_pair(first_size,second_size,memory_headroom()):
                left = workers.submit(copy_context().run,run,index,row,first)
                right = workers.submit(copy_context().run,run,index+1,next_row,second)
                yield left.result()
                yield right.result()
            else:
                # The unknown or large family runs alone. Release its source before
                # the first conversion if the screening pass consumed the reserve.
                if not can_pair(first_size,1,memory_headroom()):
                    second = None
                yield run(index,row,first)
                del first
                yield run(index+1,next_row,second)
                first = None
            del first, second
            index += 2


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
