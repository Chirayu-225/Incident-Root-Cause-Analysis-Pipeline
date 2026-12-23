# Results viewer

One read-only HTML page to browse snapshots and results. It calls no LLM and needs no API key.
Build it (PowerShell or bash, in the repo folder, with the project's environment active):

    python -m viewer.build --snapshots snapshots/recorded --results results/round3 results/holdout_rules --out viewer/out/index.html

Open it: double-click `viewer/out/index.html`, or run `Start-Process viewer\out\index.html` in PowerShell.
The page has an overview table, a scenario list and one page per scenario. No server is needed.
`--snapshots` takes more than one folder (add `snapshots/holdout`); anything missing shows as "no data".
