# Exposure service, stage 2

Python 3.12 standard library only. No packages are installed and nothing is
fetched at run time. The dashboard is served by the service itself and loads
nothing from any other host.

## Build

From this folder:

    docker build -t exposure-stage2 .

## Run

    docker run -d --name exposure-stage2 -e PORT=8080 -p 8080:8080 exposure-stage2

`PORT` is required in practice; it defaults to 8080 when unset. The service
listens on `0.0.0.0:$PORT`.

State lives in `$DATA_DIR/journal.jsonl` (default `/data` inside the container).
Every state-changing request is appended and fsynced before its response is
sent, so the state survives `docker restart` and a `kill -9` of the process.
To keep state across the removal of the container, mount a volume:

    docker run -d -e PORT=8080 -p 8080:8080 -v exposure-data:/data exposure-stage2

## Check

    curl -s http://127.0.0.1:8080/health
    # {"status": "ok"}

Open `http://127.0.0.1:8080/dashboard` in a browser and enter the ops token to
read the fleet.

A fresh service has no tokens. Load state with `POST /_test/reset` (see the
specification), then use the tokens it lists. A stage-1 export can be imported
with `POST /_test/import`; its packages become `plain`.

## Stop and restart

    docker stop exposure-stage2
    docker start exposure-stage2
