# Exposure service, stage 1

Python 3.12 standard library only. No packages are installed and nothing is
fetched at run time.

## Build

From this folder:

    docker build -t exposure-stage1 .

## Run

    docker run -d --name exposure-stage1 -e PORT=8080 -p 8080:8080 exposure-stage1

`PORT` is required in practice; it defaults to 8080 when unset. The service
listens on `0.0.0.0:$PORT`.

State lives in `$DATA_DIR/journal.jsonl` (default `/data` inside the container).
Every state-changing request is appended and fsynced before its response is
sent, so the state survives `docker restart` and a `kill -9` of the process.
To keep state across the removal of the container, mount a volume:

    docker run -d -e PORT=8080 -p 8080:8080 -v exposure-data:/data exposure-stage1

## Check

    curl -s http://127.0.0.1:8080/health
    # {"status": "ok"}

A fresh service has no tokens. Load state with `POST /_test/reset` (see the
specification), then use the tokens it lists.

## Stop and restart

    docker stop exposure-stage1
    docker start exposure-stage1
