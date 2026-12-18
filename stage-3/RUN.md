# Exposure service, stage 3

Python 3.12 standard library only. No packages are installed and nothing is
fetched at run time. The dashboard is served by the service itself and loads
nothing from any other host.

## Build

From this folder:

    docker build -t exposure-stage3 .

## Run

    docker run -d --name exposure-stage3 -e PORT=8080 -p 8080:8080 exposure-stage3

`PORT` is required in practice; it defaults to 8080 when unset. The service
listens on `0.0.0.0:$PORT`.

State lives in `$DATA_DIR/journal.jsonl` (default `/data` inside the container).
Every state-changing request is appended and fsynced before its response is
sent, so the state survives `docker restart` and a `kill -9` of the process.
To keep state across the removal of the container, mount a volume:

    docker run -d -e PORT=8080 -p 8080:8080 -v exposure-data:/data exposure-stage3

## Check

    curl -s http://127.0.0.1:8080/health
    # {"status": "ok"}

Open `http://127.0.0.1:8080/dashboard` in a browser and enter the ops token to
read the fleet.

A fresh service has no tokens. Load state with `POST /_test/reset` (see the
specification), then use the tokens it lists. A stage-1 or stage-2 export, or a
stage-3 export, can be imported with `POST /_test/import`. A stage-1 export's
packages become `plain`; stage-1 and stage-2 imports require nothing, and after
such an import `as_of` below the highest day the document records is 422.

## Stage 3 notes

- A release may carry `requires` (up to 10 `{package, range}` items). Requirements
  are validated in the release's ecosystem; a requirement on the release's own
  package, a duplicate package, or a malformed range is 422.
- `GET /exposures` rows carry `via`: the top-level packages (package names, in
  order) that reach the exposure's package through requirements between packages
  the deployment runs.
- `as_of=<day>` on `GET /exposures`, `GET /summary` and `GET /deployments/{id}`
  reads the state at the end of that day (0 to the highest accepted day, else 422).
  The service replays accepted requests up to that day into a separate state; the
  live state is never changed by a read.
- Plans follow rule 3 with the third sentence of Plans and rule 4 as replaced in
  stage 3. The walk adds the oldest closing version that rule 3 allows; when it adds
  nothing, a set search adds the fewest-upgrade set that closes the first exposure
  that has one.

### Set-search bound

Plans follow rules 3 and 4 as follows:

- Single-upgrade closures are checked exactly on every plan. An upgrade that rule 3
  allows and that closes an open exposure is always added before any set search runs.
  No budget applies to them.
- Multi-upgrade sets (2 to 4 upgrades of one deployment, `PLAN_MAX_ADD`) are searched
  only when no single closure exists and slots remain. The search may make at most
  10,000 rule-3 checks and search steps per plan (`PLAN_SET_WORK`).

The budget counts work, not time, so a plan is the same on every replay. When the
set-search budget is spent, the plan keeps the upgrades it has already chosen. Each of
them still obeys rule 3. Rule 4 then holds for all single-upgrade closures, but may
not hold for a multi-upgrade set the search did not reach.
