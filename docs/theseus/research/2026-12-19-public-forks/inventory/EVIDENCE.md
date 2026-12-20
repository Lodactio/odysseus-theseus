# Evidence manifest

The two compact archives retain the unrounded source inventories and machine-produced comparison records, without embedding complete fork source or installing any dependencies. Extract under a local research directory (not the production application):

```sh
tar -xJf inventory-evidence.tar.xz
tar -xJf ancestry-evidence.tar.xz
```

- [inventory-evidence.tar.xz](inventory-evidence.tar.xz): raw direct-fork metadata CSV/JSONL, all scanned refs, upstream branches/PR references, SHA classification, per-repository work index, coverage sample/descendant TSVs, baseline blob fingerprint JSON, and initial research scanners.
- [ancestry-evidence.tar.xz](ancestry-evidence.tar.xz): complete 1,357-tip raw ancestry/path records, normalized tree and path comparisons, partition C ancestry evidence, and read-only research scripts. These records intentionally include historical upstream subjects and paths, not recommendations.
- [repository-work-index.tsv](repository-work-index.tsv) and [unknown-branch-screen.tsv](unknown-branch-screen.tsv) are also committed uncompressed for easy browsing and filtering.
- Archive contents retain the original relative paths used in reports. Other named TSV/JSON/script evidence mentioned within those reports is inside these archives.
- The archives are compressed for repository size; they contain data and research-only repro scripts, no application source copied from forks or executable build artifacts. Their SHA-256 values are recorded below.

793946dbd924a5733849e6a9000fa63ea77f1c35b368ef9fea0dbbf1eca627f3  ancestry-evidence.tar.xz
147d3335a60b56ea2b271ffd88c14b19506d8842779d548625542500402e1520  inventory-evidence.tar.xz
