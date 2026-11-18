"""Offline audit of frozen projection failures and repeated expensive requests."""
import cProfile
from collections import Counter
from dataclasses import asdict
import io
import json
from pathlib import Path
import pstats
import socket
from unittest.mock import patch


def replay_frozen(root, source):
    from .pilot import read_json, write_json, digest, measured, published_target_inventory
    from .metrics import model_statistics
    from ThematicAtlases.domain import AtlasDocument
    from ThematicAtlases.publication.adapter import AtlasDocumentAdapter
    from ThematicAtlases.publication.documents import AtlasDocumentService
    from agentic_curator.llm.json_response import parse_json_response
    root, source = Path(root), Path(source)
    def blocked(*args, **kwargs):
        raise AssertionError('offline replay attempted network access')
    with patch.object(socket.socket, 'connect', blocked), patch.object(socket, 'create_connection', blocked):
        with measured(root, 'frozen-input-repair-replay'):
            with measured(root, 'frozen-native-validation'):
                atlas = AtlasDocument.load(source/'atlas.json')
            details = read_json(source/'harmonization_details.json')
            with measured(root, 'frozen-legacy-projection'):
                records = AtlasDocumentAdapter().to_legacy(atlas)
            profile = cProfile.Profile()
            # Read the small run envelope directly: to_mapping validates and
            # serializes the entire large document each time it is called.
            config = atlas.run.config
            with profile, measured(root, 'frozen-native-assembly'):
                rebuilt = AtlasDocumentService().assemble(records, atlas_metadata=asdict(atlas.atlas),
                    run_id=atlas.run.run_id, created_at=atlas.run.created_at, theme=atlas.atlas.theme,
                    config={**config.options, 'queries':config.queries, 'metadata_repositories':config.metadata_repositories},
                    run_status=atlas.run.status, harmonization_details=details)
            with profile, measured(root, 'frozen-native-serialization'):
                mapping = rebuilt.to_mapping()
                write_json(root/'replay'/'reprojected_atlas.json', mapping)
            # Source packages and identifiers must survive unchanged.
            assert [d.metadata for d in rebuilt.datasets] == [d.metadata for d in atlas.datasets]
            counts = published_target_inventory(mapping, details)
            assert all(row['reconciled'] for row in counts), 'projection occurrence counts do not reconcile'
            report = io.StringIO()
            pstats.Stats(profile, stream=report).strip_dirs().sort_stats('cumulative').print_stats(45)
            (root/'replay'/'profile.txt').write_text(report.getvalue())
            profile.dump_stats(str(root/'replay'/'profile.pstats'))
            calls = [read_json(p) for p in sorted((source/'model_calls').glob('*.json'))]
            parsed = Counter()
            for call in calls:
                text = (call.get('response') or {}).get('text')
                if text is None:
                    parsed['transport_failure_or_absent_text'] += 1
                    continue
                try:
                    parse_json_response(text)
                    parsed['json_parse_succeeded'] += 1
                except ValueError:
                    parsed['json_parse_failed'] += 1
            write_json(root/'replay'/'audit.json', {
                'source_atlas_sha256':digest(source/'atlas.json'),
                'source_details_sha256':digest(source/'harmonization_details.json'),
                'new_projection_sha256':digest(root/'replay'/'reprojected_atlas.json'),
                'source_metadata_unchanged':True, 'projection':counts,
                'frozen_response_parse_replay':dict(parsed), 'models':model_statistics(calls),
                'limits':['Replay repairs projection and reproduces JSON parsing; it does not re-evaluate biological labels or claim formerly invalid responses became valid.',
                          'Runtime profile covers projection and serialization; ontology/checkpoint profiles are recorded separately.']})
