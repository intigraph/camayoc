# Seeds profile test copy

`seeds.shapes.ttl` lets tests validate against the Seeds profile without a
network. It has the same triples as the public `intigraph/seeds` file (Apache-2.0)
named in `source.json`, with the upstream comment lines removed. Only tests read
it. Bootstrap still takes the profile from its owner at the pinned commit.

When the pin in `shapes/aegis/seeds-profile.json` moves, a test fails until this
copy is refreshed. In a Seeds checkout, print the new profile with
`git show <commit>:shapes/seeds.shapes.ttl`, delete lines that start with `#`
after optional spaces, keep the first line of this copy, and update `commit` in
`source.json`.
