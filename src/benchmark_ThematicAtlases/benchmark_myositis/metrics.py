"""Deterministic evidence scoring; no providers or models are constructed here."""
from collections import Counter, defaultdict
import hashlib
import json

PRICE_SOURCE = 'https://cloud.google.com/model-garden/pricing?hl=en_GB'
PRICE_DATE = '2026-11-18'


def conversion_invocation_statistics(events):
    """Count observed whole conversions independently of transport attempts."""
    finished = [event for event in events if event.get('event_type') == 'conversion_finished']
    invocations = defaultdict(set)
    unidentified = 0
    for event in finished:
        source = (event.get('attributes') or {}).get('source')
        run_id = event.get('run_id')
        if not isinstance(source, str) or not source or not isinstance(run_id, str) or not run_id:
            unidentified += 1
            continue
        invocations[source].add(run_id)
    by_source = {source: {'invocations':len(ids), 'logical_retries':max(0, len(ids)-1)}
                 for source, ids in sorted(invocations.items())}
    observed = sum(row['invocations'] for row in by_source.values())
    return {'observed_invocations':observed,
            'observed_logical_retries':sum(row['logical_retries'] for row in by_source.values()),
            'duplicate_terminal_events':len(finished)-unidentified-observed,
            'unidentified_terminal_events':unidentified, 'by_source':by_source,
            'scope':'Distinct source/run_id pairs in conversion_finished events. Repeated invocations of the exact source in this frozen benchmark are logical retries; mirrors remain separate. Excludes HTTP retries, in-progress calls and calls without terminal evidence.'}


def model_statistics(calls, validation_events=()):
    stages = defaultdict(lambda: {'calls':0, 'call_failures':0, 'transport_failures':0, 'reported_usage_calls':0,
        'wall_seconds_sum':0., 'provider_attempts':0, 'transport_retries':0,
        'attempt_counts_reported_calls':0, 'usage_counter_coverage':Counter(),
        'input_tokens':0, 'output_tokens':0, 'thinking_tokens':0, 'cached_input_tokens':0,
        'finish_reasons':Counter(), 'allowances':Counter(), 'thinking_budgets':Counter()})
    request_groups = defaultdict(list)
    for call in calls:
        row = stages[str(call.get('call_name') or 'unknown')]
        response, raw = call.get('response') or {}, call.get('raw_response') or {}
        config = response.get('generation_config') or (call.get('options') or {}).get('config') or {}
        row['calls'] += 1
        row['wall_seconds_sum'] += float(call.get('wall_seconds') or 0)
        row['call_failures'] += call.get('execution') == 'failed'
        trace = call.get('request_trace') or {}
        row['transport_failures'] += trace.get('status') == 'failed'
        attempts = trace.get('attempts')
        if isinstance(attempts, int):
            row['attempt_counts_reported_calls'] += 1
            row['provider_attempts'] += attempts
            row['transport_retries'] += max(0, attempts-1)
        usage = raw.get('usage_metadata') or {}
        row['reported_usage_calls'] += bool(usage)
        for dest, source in [('input_tokens','prompt_token_count'), ('output_tokens','candidates_token_count'),
                ('thinking_tokens','thoughts_token_count'),('cached_input_tokens','cached_content_token_count')]:
            if isinstance(usage.get(source), int):
                row[dest] += usage[source]
                row['usage_counter_coverage'][dest] += 1
        finish = response.get('finish_reason') or next((c.get('finish_reason') for c in raw.get('candidates',[]) if c.get('finish_reason')), 'unknown')
        row['finish_reasons'][finish] += 1
        row['allowances'][str(config.get('max_output_tokens', 'unknown'))] += 1
        row['thinking_budgets'][str((config.get('thinking_config') or {}).get('thinking_budget', 'unknown'))] += 1
        identity = {'prompt':call.get('prompt'), 'options':call.get('options'), 'effective_config':config,
            'provider':response.get('provider'), 'model':response.get('model')}
        key = hashlib.sha256(json.dumps(identity,sort_keys=True,default=str).encode()).hexdigest()
        request_groups[key].append(call)
    repeats = [{'request_sha256':key, 'calls':len(group), 'repeated_wall_seconds':sum(float(c.get('wall_seconds') or 0) for c in group[1:])}
               for key,group in sorted(request_groups.items()) if len(group)>1]
    validations = [e['attributes'] for e in validation_events if e.get('event_type')=='model_validation']
    for row in stages.values():
        if not row['attempt_counts_reported_calls']:
            row['provider_attempts'] = row['transport_retries'] = row['transport_failures'] = None
        for field in ('input_tokens', 'output_tokens', 'thinking_tokens', 'cached_input_tokens'):
            if not row['usage_counter_coverage'][field]:
                row[field] = None
    return {'by_stage': {k:dict(v) for k,v in sorted(stages.items())},
        'validation_layers': {name:dict(Counter(str(r.get(name,'unknown')) for r in validations))
                              for name in ('transport','finish_reason','parsing','semantic_validation','status')},
        'logical_correction_attempts': sum(r.get('attempt',1)>1 for r in validations),
        'validation_attempts':validations, 'repeated_exact_requests': repeats,
        'memoization': 'disabled; repetitions measured before considering reuse',
        'timing_scope': 'sum of calls; may overlap and is not end-to-end wall time',
        'usage_scope': 'provider-reported counters only; omitted usage is unmeasured'}


def cost_estimate(calls, embeddings):
    total, covered, cached = 0., 0, 0
    for call in calls:
        response, raw = call.get('response') or {}, call.get('raw_response') or {}
        usage = raw.get('usage_metadata')
        if response.get('model') != 'gemini-2.5-flash' or not usage:
            continue
        covered += 1
        hit = int(usage.get('cached_content_token_count') or 0)
        cached += hit
        total += (max(0,int(usage.get('prompt_token_count') or 0)-hit)*.30 + hit*.03 +
                  (int(usage.get('candidates_token_count') or 0)+int(usage.get('thoughts_token_count') or 0))*2.50)/1e6
    chars = [entry.get('billable_character_count') for call in embeddings for entry in call.get('reported_usage', [])]
    measured_chars = [n for n in chars if isinstance(n,int)]
    embedding = sum(measured_chars)*.00015/1000 if measured_chars else None
    return {'currency':'USD','price_date':PRICE_DATE,'source':PRICE_SOURCE,
        'generation_reported_usage_estimate':total if covered else None,
        'generation_calls_covered':covered,'generation_calls_unmeasured':len(calls)-covered,
        'embedding_reported_usage_estimate':embedding, 'embedding_pricing_assumption':'The published per-1000 count price is applied to provider billable_character_count; verify against billing before treating as invoiced cost.', 'embedding_usage_entries_covered':len(measured_chars),
        'standard_online_rates':{'input_per_million':.30,'cached_input_per_million':.03,'output_including_thinking_per_million':2.50,'embedding_per_1000_characters':.00015},
        'scope':'List-price estimate of reported usage, not a bill or monetary ceiling; excludes unreported failed calls, taxes, discounts, cache storage and other services.'}


def elapsed_statistics(measurements):
    phases = {name:[row for row in measurements if row['phase']==name] for name in sorted({r['phase'] for r in measurements})}
    intervals = sorted((r['started_at'],r['completed_at']) for r in measurements if r['phase'] in {'discovery','metadata','complete','discovery-invocation','metadata-invocation','complete-invocation'})
    union=[]
    for start,end in intervals:
        if union and start<=union[-1][1]:union[-1][1]=max(end,union[-1][1])
        else:union.append([start,end])
    return {'phases':phases, 'atlas_active_wall_seconds':sum(end-start for start,end in union),
        'atlas_elapsed_including_pauses_seconds':union[-1][1]-union[0][0] if union else None,
        'between_phase_pause_seconds':sum(union[i][0]-union[i-1][1] for i in range(1,len(union))),
        'rule':'CPU and RSS are reported per phase; nested stage timings overlap; peak memory is never summed.'}


def unresolved_items(atlas, details):
    """Export existing states and evidence locations without inventing decisions."""
    rows = []
    for dataset in (atlas or {}).get('datasets', []):
        status = dataset.get('metadata_status')
        if status is None or status.get('execution') != 'succeeded' or status.get('completeness') != 'complete':
            rows.append({'kind':'metadata', 'accession':dataset['dataset_id'], 'status':status,
                         'evidence':'atlas.json#/datasets', 'action':'inspect source coverage and provider diagnostics'})
    for publication in (atlas or {}).get('publications', []):
        review = publication.get('review') or {}
        status = review.get('status')
        if not review or review.get('judgement') in {None,'unsure'} or (status or {}).get('execution') in {'failed','not_run'}:
            rows.append({'kind':'review', 'publication_id':publication['publication_id'], 'status':status,
                         'judgement':review.get('judgement'), 'evidence':'atlas.json#/publications',
                         'action':'inspect available publication text, supplied context and validation evidence'})
    for i, detail in enumerate(details):
        status = detail.get('status') or {}
        reference = f'harmonization_details.json#/{i}'
        if status.get('execution') in {'failed','not_run'}:
            rows.append({'kind':'harmonization', 'accession':detail['datalink_id'], 'status':status,
                         'evidence':reference, 'action':'inspect safe error correlation and local diagnostic events'})
        for j,target in enumerate(detail.get('harmonization_targets') or []):
            fallback = target.get('field_assignment_fallback') or target.get('fallback_reason')
            skipped = target.get('harmonization_status') == 'skipped'
            if target.get('ontology_match') is not True or fallback or target.get('pending_review'):
                rows.append({'kind':'annotation', 'accession':detail['datalink_id'], 'target_id':target.get('id'),
                    'target_label':target.get('pre_hz_label'), 'derivation':target.get('derivation'),
                    'intentional_skip':skipped, 'fallback':fallback, 'ontology_match':target.get('ontology_match'),
                    'pending_review':target.get('pending_review'),
                    'evidence':f'{reference}/harmonization_targets/{j}',
                    'action':'inspect skip reason' if skipped else 'review source occurrences, candidate evidence and validation reasons'})
    return rows
