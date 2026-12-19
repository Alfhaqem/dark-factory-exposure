# FACTORY.md

This is a three-seat factory that runs in Band Desktop. One seat plans and makes the calls,
one builds, and one tries to break whatever got built. The mandates in `mandates/` don't
mention this track at all. Everything specific to Exposure goes in the single message I
send at the start (`dispatch.txt`), so the same three mandates should work on a different
problem.

## The seats

**Coordinator** (Claude Code, `claude-haiku-5-5`, effort medium). Turns each spec into a
numbered checklist, writes every handoff, settles every ambiguity, and closes each stage:
it copies the folder forward, commits the copy and reports. It doesn't write product code
or give the final verdict on a change.

**Implementer** (same harness and model). Owns all the code in the current stage folder
and commits once per work item. It takes work only from the Coordinator and sends its
questions there.

**Reviewer** (same harness and model). Writes its own acceptance checks from the spec while
the Implementer is still building, commits them to `review/`, then gives ACCEPT or REJECT
on an exact revision with evidence. It never touches the implementation.

All three are Band "owned" Claude Code seats in auto permission mode. Owned seats only work
while they're handling a message, which matters more than you'd think. A lot of the
"Working rules" in the mandates exist because of it.

I put every seat on Haiku to keep token costs down. That was a deliberate trade, and it
probably means more review rounds than a stronger model would need.

## Setting it up yourself

1. Install Band Desktop (I used 0.6.3) and Docker. Clone the kickoff repository and set up
   its venv with Playwright Chromium. The Reviewer uses that browser to look at the UI.
2. In Band Desktop, create three owned Claude Code seats called Coordinator, Implementer and
   Reviewer, with the model and effort above.
3. Link each seat to its mandate. The link is live, and the seat picks the mandate up the
   next time it starts:
   ```sh
   band agent instructions set --as <owner>/coordinator --instructions-file mandates/coordinator.md
   band agent instructions set --as <owner>/implementer --instructions-file mandates/implementer.md
   band agent instructions set --as <owner>/reviewer    --instructions-file mandates/reviewer.md
   ```
4. Make an empty git repo for the result, then a new room with the three seats in it. A new
   room gives every seat a fresh session, so nothing carries over from earlier runs.
5. Send the dispatch once, to the Coordinator, from a terminal:
   ```sh
   band room send <room-id> "$(cat dispatch.txt)" --mention <coordinator-participant-id>
   ```
   I send it from the CLI because pasting a long message into Band's composer lagged badly
   for me, and once the paste got lost entirely. After that, don't post anything in the room.
6. Keep the machine awake until the final report. Sleep freezes the seats mid-turn. On
   Linux I used `systemd-inhibit --what=handle-lid-switch:sleep ... sleep infinity`.

Two setup problems cost me time on Linux and may save you some:
- The seat runtime check kept failing until I symlinked `~/.local/share/jam/daemon/jam` to
  `/usr/bin/jam`.
- An old `ANTHROPIC_BASE_URL` proxy setting left in `~/.claude/settings.json` made every
  seat fail with `ECONNREFUSED` until I removed it.

## How a stage runs

1. The Coordinator reads only the current stage's spec and turns it into a numbered
   checklist that quotes the spec's own wording. It includes requirements the shipped
   checks never test, because those are the ones that get missed. Exact rules are quoted
   word for word. Every time limit gets two lines: the operation has to enforce its own
   deadline, and it has to be timed on full-size workloads.
2. It sends the same complete handoff to the Implementer and the Reviewer at the same time.
   The handoff has the task, the full spec text, the checklist and absolute paths. In later
   stages it repeats the full text of every earlier stage that still applies. Long handoffs
   go out as numbered parts. A handoff never says "see my earlier message", because a seat
   that wakes up only has what it was just sent.
3. While the Implementer builds, the Reviewer writes its own checks from the spec and
   commits them.
4. The Implementer commits, builds the container, runs every stage's checks plus
   full-size workloads, and hands over a revision hash with its measurements.
5. The Reviewer checks out exactly that revision and builds it from scratch. It runs
   everything, plays full workloads one at a time, and looks at the UI at phone and desktop
   width. It answers ACCEPT or REJECT, and every defect comes with evidence.
6. Once a stage is accepted, the Coordinator copies the folder forward, commits the copy,
   closes the stage's room tasks and posts a report. Only then does the next spec get
   opened.

## How it catches bad work

- **Review always happens on an exact revision**, using checks the Reviewer wrote from the
  spec before it saw the code.
- **Speed is tested on realistic load, not toy data.** The Reviewer plays complete
  default-size quarters from the supplied simulator, every variant, one at a time. A single
  request over the limit is enough to reject. I learned this one the hard way (see run 2
  below).
- **An approximation of a rule counts as a defect**, even if the approximation looks smarter.
- **Someone looks at the UI.** The Reviewer checks it at 390 px and 1280 px for labels,
  identifiers, distinct states, and empty, loading and error states.
- **Rework is capped.** Two rejections for the same requirement force a decision in the room
  about a different approach, and nobody polishes work that's already accepted.

In the submitted run, all of this paid off in stage 3:
1. The first attempt was too slow: in a full quarter, one daily plan came back after the
   1-second limit, and the Reviewer rejected it.
2. The Implementer added a work budget to the planner. The Reviewer rejected that too,
   because with the budget in place the plan was skipping an upgrade the spec's rule
   requires.
3. The third attempt kept single-upgrade closures exact and put the budget only on
   multi-upgrade sets. It was accepted.

In stage 4 it went the other way. The Reviewer found two mistakes in its own tests, the
Coordinator ruled on them by quoting the spec, and the tests were fixed rather than the code.

## Design choices, and what they cost

- **One seat makes decisions.** My first attempt stalled because every seat was waiting on
  another. One decider fixes that, at the price of a bottleneck at stage boundaries.
- **The whole spec goes in every handoff.** Seats missed things when a handoff just pointed
  back at an old message. The cost is long, multi-part handoffs.
- **The Reviewer prepares in parallel.** That saves wall-clock time, and because the checks
  are written before the code exists, they aren't shaped by it. The cost is that some of
  the Reviewer's tests turned out to be wrong and needed correcting, in stages 1 and 4.
- **Full-workload timing before every acceptance.** The shipped checks never use realistic
  sizes, but the score does. Each quarter takes 5–10 minutes to play, so stages take
  longer.
- **Only one timing run at a time.** Parallel runs made the numbers meaningless. The cost
  is serial review.

## How I got here: three runs

The earlier runs were factory development, not the entry, but they're where every rule
in the mandates came from.

**Run 0** stalled in stage 1. A seat acknowledged its task and then waited, and soon every
seat was waiting on another. I added the working rules: start assigned work in the same
turn, only the Coordinator decides, and never end a turn with every seat waiting.

**Run 1** (8 hours) got all four stages accepted, but it had problems I only found
afterwards:
- When I replayed full quarters myself, stage 4 broke on slow scan requests.
- The dashboard was unstyled, unlabelled and unusable on a phone.
- The run stalled for 2.5 hours because a decision didn't @mention the seat it unblocked.
- It spent 7 hours on timing rounds right at the edge of the limit.

From that I added the UI rules, the rule to @mention every seat that has to act, a target
of half the time limit, a ban on optional rounds, exact quoting of rules, and repeating
earlier stages' text in handoffs.

**Run 2** (3 h 50 min) also got all four stages accepted. It had a good dashboard and the
best planner of any run. But in full quarters, 17 of its 90 daily plans took over a second,
the worst 8.1 s, which means every stage-3 and stage-4 quarter would have scored zero. The
Reviewer had only timed its own small fixtures. So I added full-size workload timing by
both seats, a self-enforced deadline on every time-limited operation, one timer at a time,
and a rule to stop every process you start.

**Run 3** (4 h 38 min) is the one submitted. All four stages were accepted, and every full
quarter completes.

To compare them fairly, I played the same quarters against each run: seed 101, default
size, one at a time on an otherwise idle machine. Lower loss is better. ✗ means the quarter
broke because a response took over a second.

| Quarter | Run 1 | Run 2 | Run 3 |
|---|---|---|---|
| Stage 3, standard | 358,846,722 | ✗ plans | **214,402,114** |
| Stage 3, staggered | 372,285,805 | ✗ plans | **300,310,432** |
| Stage 4, standard | ✗ scans | ✗ plans | **220,185,377** |
| Stage 4, interrupted | ✗ scans | ✗ plans | **331,113,320** |

With no time limit, run 2's planner scored 216,365,506 on the first quarter. So run 3
matched run 2's planning quality and still answered in time.

The Reviewer's own stage-4 timing in run 3, on seed 1 at default size: the standard,
shared, staggered and interrupted quarters all completed and passed the audit, with losses
of 264.7M, 357.6M, 341.5M and 377.8M. The slowest single response was 0.286 s, on
`POST /plans`.

## Time and cost of the submitted run

**Time:** about 4 h 38 min, from my dispatch at 21:10 to the last seat message at 01:48
(UTC+8).

| Stage | Time | Note |
|---|---|---|
| 1 | 43 min | |
| 2 | 55 min | |
| 3 | 1 h 57 min | includes the two rejections |
| 4 | 1 h 2 min | |

**Commits:** the Reviewer made 16, the Implementer 7 and the Coordinator 3, plus my one
commit adding the mandates.

**Tokens** (from `usage.json`, the three seat sessions only), all on `claude-haiku-5-5`:

| Kind | Tokens |
|---|---|
| Output | 874,844 |
| Uncached input | 1,118 |
| Cache writes | 1,620,401 |
| Cache reads | 104,243,847 |

**Money:** the seats were signed in with my Claude Pro subscription, so the run didn't
create a per-token bill. At Haiku 5.5's API list prices ($0.10 per million input tokens,
$0.50 per million output tokens, for prompts up to 100K tokens), the output alone would be
about $0.44. I don't have published cache prices for Haiku 5.5. If they follow the usual
ratios (writes at 1.25× the input price, reads at 0.1×), the whole run comes to roughly
$1.70 at API rates. Some seat contexts probably grew past 100K tokens, where a higher rate
applies, so treat $1.70 as a lower bound.

The development runs (0, 1, 2 and the toy track) used about 1.8 million more Haiku output
tokens. They aren't in `usage.json`.

## What the seats had access to

- Each seat ran on my Claude Code install. Before the runs I moved my global `CLAUDE.md`,
  rules, skills, commands and local MCP servers out of the way. I also disabled every plugin
  except `band-peer@jam`, which is Band's own seat plugin.
- My claude.ai account connectors were still loaded in the seat sessions: Canva, Claude
  Docs, Gmail, Google Calendar, Docs, Drive, Sheets and Slides, and Hugging Face. I checked
  the session logs, and no seat called any of them. They used only Band's messaging and
  task tools, Bash, file read, edit and write, and Monitor.
- There are no credentials in the repo or in the room log.

## Known issues

- **The Coordinator never posted its final report.** It wrote the report as an internal
  thought and ended its turn without sending it to the room. You can find it in `room.json`
  as a thought. The mandate says to post a report when each stage closes, but nothing
  checks that the last one actually went out. That's the next rule I'd add.
- The Reviewer timed default-size workloads, not the largest sizes the generator allows.
- The dashboard shows the first 50 exposures, which is what the spec asks for, but it
  doesn't tell you there are more.
- Stage 3 is the slow part of the run. A full quarter takes minutes to play, and it needed
  three attempts.
