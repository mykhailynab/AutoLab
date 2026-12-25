# methods/

The code that queue items run: training, evaluation, the changes you try. Items start in `common/`, so a command reads `python3 methods/train.py --out $OUT`.

Good habits: write everything to `$OUT`; write `results.json` (numbers) and `samples.csv` (one row per test case, with a column `unit`), because the tests in
`tests/` read those; append one line of JSON per step to `$OUT/progress.jsonl` for long runs, so that `lab.py watch` notices when a number stops being finite; print the seed and settings.

| script | what |
|---|---|
