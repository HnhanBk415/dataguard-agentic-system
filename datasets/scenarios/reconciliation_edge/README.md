# reconciliation_edge

Synthetic fault-injection fixture (same headers as `coffee_001`) for the reconciliation
cases the demo data does not contain. Expected findings, independent of engine code:

| Records | Expected case |
|---|---|
| D101 + TXN-EDGE-01 (120k of 300k, exact code) | PARTIAL_PAYMENT |
| TXN-EDGE-02 (90k, no code; D102 and D103 both 90k) | AMBIGUOUS_MATCH, review only |
| TXN-EDGE-03 (Reversed, names D104) | REVERSED_PAYMENT; D104 stays uncovered |
| TXN-EDGE-04 settlement 500k + 200k > 600k | ALLOCATION_OVERFLOW per line, no match |
| TXN-EDGE-05/06 (100k each, 3 min apart, both name D107) | ALLOCATION_OVERFLOW on D107 + POSSIBLE_DUPLICATE |

`raw_mixed/` holds the same orders as XLSX (sheet `orders`) and the same bank rows as a
SQLite table `bank_statement`, so the pipeline is exercised on all three source types.
The amounts in SQLite are stored as TEXT on purpose: the loader returns text either way.
