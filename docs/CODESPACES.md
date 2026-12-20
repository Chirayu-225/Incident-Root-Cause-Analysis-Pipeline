# Recording in GitHub Codespaces

Docker is not installed on the laptop, so the scenarios are recorded in a Codespace. Recording needs no LLM key
and no secret. Only the snapshot files come back to the laptop.

Nothing here has been run yet. The first session is also the first test of the Docker stack, the live backend and
the new scenario variations. Read "Likely first fixes" before you start.

## Before you start

- A Codespace uses your free monthly hours and storage. Check them at github.com/settings/billing.
- The dev container asks for 4 cores. The stack needs about 4 GB of memory.
- **Stop the Codespace after every session and delete it when you finish** (the last section).

## 1. Create the Codespace

On GitHub open the repository, then **Code > Codespaces > Create codespace on main**. The first start takes a few
minutes: it builds the dev container (Python 3.11, Docker inside the Codespace) and runs the `postCreateCommand`,
which creates `.venv` and installs the project with the dev extras.

In the Codespace terminal:

```bash
source .venv/bin/activate
docker --version && docker compose version
pytest -q          # all pass, 1 skipped (the parity test)
```

## 2. Start the app and the telemetry

```bash
docker compose --profile app --profile telemetry up -d --build --wait
```

The first run builds the images and seeds 2 million orders, so it takes several minutes. `--wait` returns when
every service is healthy. If it fails, run `docker compose --profile app --profile telemetry ps` and
`docker compose --profile app --profile telemetry logs <service>`.

## 3. Check that metrics, logs and traces appear

Send traffic for a few minutes (the rules use 1-minute windows, so wait at least 2 minutes):

```bash
docker compose --profile load run -d --rm -e RATE=20 -e DURATION=10m k6
```

Then check each store. Each command should return data, not an empty list:

```bash
# Metrics: raw names, then the derived series the agent reads
curl -s 'localhost:9090/api/v1/label/__name__/values' | python -m json.tool | grep rca_
curl -s 'localhost:9090/api/v1/query?query=rca:p95_latency_ms' | python -m json.tool | head -30

# Logs
curl -sG localhost:3100/loki/api/v1/query_range --data-urlencode 'query={service_name=~".+"}' \
  --data-urlencode 'limit=5' | python -m json.tool | head -40

# Traces
curl -s 'localhost:3200/api/search?limit=5' | python -m json.tool | head -40
```

Then check that the live backend reads all three the way the tools will:

```bash
python - <<'EOF'
import time
from rca.backends.live import LiveBackend
now = int(time.time())
b = LiveBackend(now, now - 600, "check")
print(b.query_metrics("api-service", "p95_latency_ms", now - 600, now)["summary"])
print(b.search_logs("any", "WARN", "", now - 600, now)["count"])
print(b.find_traces("api-service", 0, "any", now - 600, now)["count"])
EOF
```

If something is empty, fix it now (see "Likely first fixes") before you record anything.

## 4. Record one scenario

```bash
make record-one ID=slow_db_query_v1
```

It resets the stack (`down -v`), starts the load, injects the fault, waits, and writes
`snapshots/recorded/slow_db_query_v1.db`. Plan for about 15 minutes. The IDs are in `eval/scenarios.yaml`.
`python -m faults.injector inject <fault> [service] [strength]` starts one fault by hand if you need to look at it.

## 5. Leak check and parity test

Run this right after the recording. Do not reset the stack in between: the parity test compares the snapshot with
the live telemetry of the same window.

```bash
make check-snapshot ID=slow_db_query_v1
```

It runs `python -m rca.leakcheck` on the file, then `python -m rca.validity` (the validity rule, see
`docs/validity-rule.md`), then `RCA_PARITY_SNAPSHOT=<file> pytest tests/test_parity.py`.
All three must pass before you record the other scenarios. `make check-valid` runs the validity rule on every
recorded file. To run the parity test by hand:

```bash
RCA_PARITY_SNAPSHOT=snapshots/recorded/slow_db_query_v1.db pytest -q tests/test_parity.py
```

## 6. Download only the snapshot files

The snapshot files are not in git (`snapshots/recorded/` is ignored). Copy them to the laptop in one of two ways.

- In the browser or VS Code: open `snapshots/recorded/`, right-click a `.db` file, **Download**.
- With the GitHub CLI on the laptop:

  ```powershell
  gh codespace list
  gh codespace cp -e "remote:/workspaces/Incident-Root-Cause-Analysis-Pipeline/snapshots/recorded/*.db" ./snapshots/recorded/
  ```

  Run `pwd` in the Codespace if the workspace path is different.

Do not download `.cache`, `runtime`, Docker volumes or the `.venv`.

## 7. Stop the Codespace, and delete it when you finish

**Stop it after every session.** An idle Codespace keeps using your hours until it times out.
Use **Codespaces: Stop Current Codespace** in the command palette, or **Stop codespace** at github.com/codespaces,
or from the laptop:

```powershell
gh codespace stop
```

**Delete it when you finish all recording.** A stopped Codespace still uses storage.

```powershell
gh codespace delete
```

Deleting removes everything in it, including snapshots you have not downloaded. Download first.

## Likely first fixes

None of this has run against real services. These are the places I expect to break, most likely first.

**Metric names (`telemetry/rules.yml`)**

1. The OpenTelemetry-to-Prometheus names may differ from the ones in the rules. The rules expect
   `rca_http_server_requests_total`, `rca_http_server_duration_ms_bucket`, `rca_worker_jobs_total`,
   `rca_worker_job_duration_ms_bucket`, `rca_db_query_duration_ms_{count,bucket}`, `rca_process_cpu`,
   `rca_process_memory_mb`, `rca_db_pool_in_use`, `rca_worker_queue_length` and `rca_cache_requests_total`.
   Compare with the `label/__name__/values` output in step 3. A unit suffix or a different counter suffix means
   every `rca:` series is empty.
2. The labels may differ: `service_name` (from `resource_to_telemetry_conversion`), `status_class` and `result`.
3. The constant-label trick `label_replace(sum(...), "service", "postgres", "", "")` for postgres and redis may
   not give a `service` label. If `rca:p95_latency_ms{service="postgres"}` is empty, rewrite it.
4. `rca:cpu_usage` comes from `psutil` and can be above 1 on several cores. The rules baseline uses a 0.85
   threshold on it.

**Loki parsing (`rca/backends/live.py`, `_logs`)**

5. The code reads `severity_text` and `trace_id` from the stream labels. Loki 3 stores them as structured
   metadata. If they are missing from `stream`, read the third element of each `values` entry and send the header
   `X-Loki-Response-Encoding-Flags: categorize-labels`. Every log line would otherwise be treated as INFO.
6. OpenTelemetry may log the level as `WARNING`. The code maps it to `WARN`; check the real values.

**Tempo parsing (`rca/backends/live.py`, `_find_traces`, `_trace_spans`)**

7. The search response may not include span names. The code falls back to `rootTraceName`, which can differ
   from the snapshot's span name.
8. `_find_traces` returns `status: "any"` when you search with `any`, but the snapshot returns the real status
   (`ok` or `error`). The parity test will fail on this.
9. The exporter keeps at most 400 traces (`recorder/exporter.py`, `MAX_TRACES`) while the live search returns up to
   500. At 20 requests per second there are thousands of traces, so the counts will differ. Both sides need the
   same cap and the same order.
10. `/api/traces/<id>` may answer in protobuf unless the request has `Accept: application/json`.
11. Traces appear in search a while after they end. The recording waits `flush_s` seconds before it reads the data.
    `eval/scenarios.yaml` sets `flush_s: 180`, and all snapshots were recorded with it. 30 s was not enough in
    `bad_config_deploy_v1`: hung requests finish in a burst when the fault ends. If the last traces are still
    missing, raise `flush_s` there.

**New scenario variations (also unverified)**

12. I removed `DB_POOL_SIZE`, `DATABASE_HOST` and `ORDER_URL` from `docker-compose.yml`: `environment:` beats
    `env_file:`, so the injector's settings were ignored. After an injection, check with
    `docker compose exec order-service env | grep DB_POOL_SIZE`.
13. Check that each strength level shows a symptom. The weakest level at low traffic may not trigger the alert.
    Most doubtful: `db_pool_exhausted` (fast queries may never fill a pool of 5), `cache_stampede` (15 s and 5 s
    cache lifetimes both give almost no hits), and the weak levels of `dependency_failure`.
14. `slow_db_query` strength uses a partial index. If Postgres picks a generic plan, every query is slow whatever
    the strength. `dependency_failure` strength resets a share of new connections; if the clients keep old
    connections, the error rate falls over time.
15. If a variation has no clear symptom at its strength, lower the difficulty in `faults/catalog.yaml`
    (`strengths:`), not in the labels.
