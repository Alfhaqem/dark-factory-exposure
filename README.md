# Exposure, built by a three-seat Band factory

**Team:** Aliff Haqem (solo)
**Track:** Exposure, Starfield x BAND Dark Factory hackathon
**Stage reached:** 4 of 4. Every stage folder claims its stage on the shipped checks in isolated mode.

I didn't write the code in this repository. Three Claude Code seats in Band Desktop wrote
it: a Coordinator, an Implementer and a Reviewer, all running `claude-haiku-5-5`. My part
was building the factory (the mandates, the setup, the dispatch) and then staying out of
the way. For the submitted run I sent one message to start it and nothing after that.

## What's where

- `FACTORY.md` explains how the factory works, why it's built this way, what went wrong in
  the earlier runs, and what the run cost. If you only read one file, read this one.
- `mandates/` holds one mandate per seat. They're generic on purpose: nothing in them is
  about this track.
- `dispatch.txt` is the one message I sent to start the run. Everything specific to
  Exposure is in it, not in the mandates.
- `stage-1/` to `stage-4/` are four complete services. Each started as a copy of the
  previous stage and was extended. Each has its own `Dockerfile` and `RUN.md`.
- `review/` is the Reviewer's own test suite: acceptance checks, regressions, timing
  scripts and dashboard screenshots, all committed during the run.
- `room.json` is the full Band session for the submitted run, downloaded and left unedited.
- `usage.json` is the token usage for the three seat sessions of that run.

## Running it

```sh
docker build -t exposure-stage4 stage-4
docker run --rm -e PORT=8080 -p 8080:8080 exposure-stage4
curl -s http://localhost:8080/health
```

From stage 2 onward there's a dashboard at `http://localhost:8080/dashboard`. Each
folder's `RUN.md` has the details, including how to keep state across a restart.

## How the run went

- **Stage 1** was accepted at `0aa4b2c` on the first try.
- **Stage 2** was accepted at `d4d1c01` on the first try. The Reviewer checked the
  dashboard in a real browser at phone and desktop width.
- **Stage 3** took three attempts and was accepted at `f161706`. The first answered a
  daily plan too slowly in a full simulated quarter. The second fixed the speed but broke
  one of the spec's plan rules.
- **Stage 4** was accepted at `723636f`, after the Reviewer played four full quarters with
  the slowest response at 0.286 s.

The run took about 4 hours 38 minutes, from my dispatch at 21:10 to the last seat message
at 01:48 (UTC+8). This was the third full run. `FACTORY.md` explains what the first two
taught me and what I changed because of them.
