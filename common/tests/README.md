# tests/

Auto-tests: each is a command that reads results in `$RUNS`, prints for humans and writes JSON to `$LAB_RESULT` (contract: [docs/HOWTO.md](../../docs/HOWTO.md)).

| script | what |
|---|---|
| `labtest.py` | helper that every test uses: `Report`, `finished` |
| `compare.py` | difference or equivalence of two arms, paired, with interval |
| `value_check.py` | a number in a JSON file against a limit |
