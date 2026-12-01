"""Trace-local species decisions and exact producer compatibility attestations."""
import hashlib
import json


def policy_taxon(store, requested=None, *, initialize=False):
    if requested is not None and (type(requested) is not int or requested <= 0):
        raise ValueError("required_sample_taxon must be a positive NCBI taxonomy ID")
    if not hasattr(store, 'get_meta'):
        return requested
    saved = store.get_meta('required_sample_taxon')
    if requested is not None and saved is not None and requested != saved:
        raise ValueError("required_sample_taxon differs from the trace")
    if requested is not None and saved is None and initialize:
        store.set_meta('required_sample_taxon', requested)
    return requested if requested is not None else saved


def is_exclusion(decision, taxon):
    return bool(taxon and decision and decision.get('policy') == 1
                and decision.get('required_sample_taxon') == taxon and decision.get('source_sha256')
                and decision.get('disposition') == 'excluded')


def excluded_keys(store):
    taxon = policy_taxon(store)
    return {row['key'] for row in store.items('species_screen') if is_exclusion(row.get('payload'),taxon)} if taxon else set()


def decision_for(store, key, taxon):
    if store is None or not taxon:
        return {}
    return (store.get('species_screen',key) or {}).get('payload') or {}


def save_screen(store, key, ordinal, decision, record):
    if store is None:
        return
    old = decision_for(store, key, decision['required_sample_taxon'])
    result = dict(decision)
    for field in ('publications','original_datalinks'):
        values = list(old.get(field) or [])
        for obj in record.get(field) or ():
            entry = {k:v for k,v in obj.items() if k not in {'text','full_text_links'}} if isinstance(obj,dict) else obj
            if entry not in values:
                values.append(entry)
        result[field] = values
    if result != old:
        store.put('species_screen',key,ordinal,'available',payload=result)


def settings_hash(settings):
    return hashlib.sha256(json.dumps(settings,sort_keys=True).encode()).hexdigest()


def attest_saved(store, key, saved, old_settings, new_settings):
    from .metadata_recovery import _version
    original = settings_hash(old_settings)
    if (saved['payload']['input_hash'] != original or not old_settings.get('msc') or not new_settings.get('msc')
            or {k:v for k,v in old_settings.items() if k!='msc'} != {k:v for k,v in new_settings.items() if k!='msc'}):
        raise ValueError("Saved conversion settings differ outside the converter release")
    target = settings_hash(new_settings)
    store.set_meta('conversion_compat/'+target+'/'+key,
                   {'trace':store.path.parent.name, 'attempt':_version(saved), 'original':original})


def compatible(store, key, saved, target):
    from .metadata_recovery import _version
    if not saved:
        return False
    original = (saved.get('payload') or {}).get('input_hash')
    if original == target:
        return True
    if not hasattr(store,'get_meta'):
        return False
    attestation = store.get_meta('conversion_compat/'+target+'/'+key)
    return attestation == {'trace':store.path.parent.name, 'attempt':_version(saved), 'original':original}
