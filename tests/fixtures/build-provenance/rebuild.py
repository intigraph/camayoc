"""Reproduce the offline Quipu wheel inventory from two pinned release files."""
import hashlib
import json
from pathlib import Path
import sys
import zipfile

WHEEL_SHA256 = 'ec5608a98a740a696ee3a165d3fc9eec7757b441abf1d546a77d82ae94d8ada3'
SOURCE_SHA256 = '1a031478f3a51822e7e0cdbbbdde8226f779d8bd33d3af81f3d06d2928aa58fc'


def inventory(wheel, source):
    for path, expected in [(wheel, WHEEL_SHA256), (source, SOURCE_SHA256)]:
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f'unexpected release file: {path}')
    with zipfile.ZipFile(wheel) as archive:
        bom = json.loads(archive.read('quipu_kg-0.19.23.dist-info/sboms/quipu-kg.cyclonedx.json'))

    # The local Rust dependency is the tagged checkout. Identify its source
    # archive explicitly, without changing how ingress treats untrusted SBOMs.
    local, = [c for c in bom['components'] if not c.get('hashes')]
    if local['bom-ref'] != 'path+file:///home/runner/work/quipu/quipu#quipu-ai@0.19.23':
        raise ValueError('unexpected component without a checksum')
    local['hashes'] = [{'alg': 'SHA-256', 'content': SOURCE_SHA256}]
    result = {key: bom[key] for key in ('bomFormat', 'specVersion', 'version')}
    result['components'] = [
        {key: c[key] for key in ('type', 'name', 'version', 'hashes')} for c in bom['components']
    ]
    return result


if __name__ == '__main__':
    data = inventory(Path(sys.argv[1]), Path(sys.argv[2]))
    print(json.dumps(data, indent=2))
