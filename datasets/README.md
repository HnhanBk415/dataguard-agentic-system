# Datasets

Synthetic fixtures only (no real financial data). Committed to git.

```text
datasets/
├── coffee_001/            # schema variant 1: raw/*.csv|xlsx, mapping.yaml, rulebook.md
├── minimart_001/          # schema variant 2 (same domain, different headers)
├── schema_variant_003/    # schema variant 3
└── scenarios/             # happy, repair (P100 -> P101), safe stop, drift, split
```

Raw files are immutable inputs. The runtime database is created under `var/` (gitignored) by the local seed/reset CLI.
