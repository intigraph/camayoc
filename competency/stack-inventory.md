# Stack inventory

1. Which release and reviewed pin does each stack member have, and which host
   roles need it?
2. What did each host last report for a member: which copies, at which versions
   and paths, along exactly which PATH, when, and by which reporter?
3. Where does an installed member differ from what its host needs, why (behind,
   ahead, missing, installed but not on the job's PATH, or duplicate), and since
   when?
4. Which host and member pairs are UNKNOWN because no report arrived inside the
   interval or the version cannot be compared?

`stack_install_gap` answers questions 3 and 4 in one read. A pair it cannot
judge is a row with status `unknown`; it is never left out as if it were
current. The design is in [Stack inventory](../docs/design/stack-inventory.md).
