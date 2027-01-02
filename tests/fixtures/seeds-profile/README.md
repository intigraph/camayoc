# Seeds profile test copy

`seeds.shapes.ttl` lets tests validate against the Seeds profile without a
network. It has the same triples as the public `intigraph/seeds` file (Apache-2.0)
named in `source.json`, with the upstream comment lines removed. Only tests read
it. Bootstrap still takes the profile from its owner at the pinned commit.

When the pin in `shapes/aegis/seeds-profile.json` moves, a test fails until this
copy is refreshed. With rdflib installed and a Seeds checkout that has the new
commit, run `python tests/seeds_fixture.py <seeds-checkout>`. It checks that the
triples are unchanged and writes both files here. Do not edit `source.json` by
hand: its checksum covers the commit together with the copy, so a new commit
beside an old copy fails the test.
