# Brief release pinning

The declaration in `interfaces/brief.toml` owns these offline questions. The
executable cases are in `tests/test_brief_interface.py`, using a fake recipe
that writes only inside its temporary fixture directory.

1. Does a valid release tag invoke the configured argv once and assert `pinSha`,
   `artifactSha256`, `stagingPath` and `rehearsalRun` on its Receipt?
2. Does a bad tag produce a validation refusal without starting a process?
3. Does an already pinned tag produce an asserted no-op Receipt carrying the
   original evidence, without starting the recipe again?
4. Does missing or malformed recipe evidence produce a precondition refusal,
   with no success evidence asserted?

The four evidence predicates use the interface's configured namespace. They
record observed recipe output at call time, rather than judging whether a pin
is still current. The `noOp` marker records whether this call reused a pin.
