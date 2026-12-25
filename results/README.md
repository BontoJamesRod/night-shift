`runs-qwen3.5-4b.jsonl` has one line for each of the 84 runs, right or wrong. `experiment.json` is the summary the site shows, made from it by `python -m nightshift experiment report --open qwen3.5:4b`.

In team runs, `first_correct` says whether the lead was right before the reviewer spoke. It was worked out afterwards from the saved events of the same runs.
