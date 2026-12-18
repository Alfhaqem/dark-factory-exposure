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

The set search in a plan is bounded, as room decision F5 requires:

- at most 4 upgrades are added to one deployment by one set (`PLAN_MAX_ADD`);
- at most 10,000 work units are spent per plan request (`PLAN_WORK`). One unit is
  one rule-3 check of a candidate upgrade or one set-search step. The budget counts
  work rather than time, so a plan is the same on every replay.

When either bound is hit, the plan keeps the upgrades it has already chosen. Those
upgrades still satisfy rules 3 and 4 as far as the bound let them be checked.

## Stop and restart

    docker stop exposure-stage3
    docker start exposure-stage3
