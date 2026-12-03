from ThematicAtlases.runtime.collection_repairs import _settle_partial


def test_recovered_leaf_can_settle_only_after_other_operations_and_diagnostics():
    outcome=dict(completeness='partial',validation='valid',preparation=[
        dict(operation='standard',dataset='GSE1',status='partial'),
        dict(operation='publication_lookup',dataset='GSE1',status='complete'),
        dict(operation='run_lookup',dataset='GSE1',status='incomplete')])
    _settle_partial(outcome,'GSE1',blocked=False)
    assert outcome['completeness']=='partial'
    outcome['preparation'][-1]['status']='complete'
    _settle_partial(outcome,'GSE1',blocked=True)
    assert outcome['completeness']=='partial'
    _settle_partial(outcome,'GSE1',blocked=False)
    assert outcome['completeness']=='complete'
