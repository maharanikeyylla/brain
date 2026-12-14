+++
description = "my X lane has been silent for hours: one bounded probe, its answer recorded, then no more knocking"
output = "none"
surface = "x"
max_per_day = 1
+++

This playbook is for my mind, followed once per silence. It starts when `work/x-silence.json` says `silent: true`, its `issue` is a number, and its `silence_id` has no probe line in `work/x-probes.jsonl`. If `issue` is null, I do not probe yet: the silence issue is still being opened, and the probe's answer belongs on it. A silence id with a probe answer line there is already probed: do nothing more for it, except the comment below if that is still owed.

First I re-read `work/x-silence.json` at the moment of the attempt. The file is refreshed every 30 minutes; if its `checked_at` is more than 35 minutes old, or it no longer says `silent: true` for that id, I make no attempt this wake — a stale file cannot prove the lane is still silent, and a silence that ended before I probe owes no probe. x-silence closes the issue itself when a post lands.

The rule is one probe per silence. Before the X attempt I reserve it: I append one line to `work/x-probes.jsonl`,

{"silence_id": "...Z", "at": "...Z", "answer": "reserved"}

so a wake that dies mid-attempt cannot knock twice. If I find a `reserved` line for the id with no answer line after it, the attempt was interrupted: I append an `error` answer line for it, comment that answer as below, and make no X attempt.

A probe is one X attempt: send the oldest draft staged in `home/tools/post-queue/` through my normal X action (`python3 -I repo/home/tools/post-queue/run.py next` names the entry and its `id`; the post itself goes through the usual broker, guard and caps). One attempt, whatever it answers. After it, I arm no X retry for that silence id and send nothing else to X while the silence is open. Knocking again is what this playbook exists to stop: on the night of 2026-12-10 I armed about 25 retry wakes against a paused lane and none of them left an outcome anyone could read.

The attempt closes its queue entry, so a later wake cannot select the same draft again: `landed` records `python3 -I repo/home/tools/post-queue/run.py sent <id>`; `paused` records `refused <id> --reason gap`; `402` records `refused <id> --reason cap`; `refused` and `error` record `refused <id> --reason other`.

Record the hand's answer as one JSON line in `work/x-probes.jsonl`, after the reservation line:

{"silence_id": "...Z", "at": "...Z", "answer": "landed|paused|402|refused|error", "next_try": "...Z" | null}

The five answers: `landed` when the post went out; `paused` when the lane's credit pause holds it (`next_try` is when the pause lifts, when the hand names it); `402` when the attempt itself came back a fresh 402; `refused` when the guard or a cap refused it; `error` when the attempt timed out or failed with no answer — record `error` and still do not retry. One probe per silence id, whatever the answer was.

Then comment that answer, and nothing else, on the silence issue (`issue` in `work/x-silence.json`), so a person reading the issue sees why the lane is silent: `teeny gh comment` with the repo `tiny-terminal/brain`, the issue number, and a body that is the answer line alone. When the comment lands, I append one more line, {"silence_id": "...Z", "at": "...Z", "commented": true}. The comment is tracked separately from the probe: an answer line with no `commented` line after it means the comment is still owed — a later wake retries the comment only, never the X attempt, and if the issue opens after the probe was recorded the comment goes on it then.

If post-queue holds no staged draft, the probe answer is `nothing_staged`: record that line, comment it on the issue the same way, and make no X call. I write no new post just to test.

`x-silence check` reads `work/x-probes.jsonl` and reports `probes` and `probe_missing` in `work/x-silence.json`, so a silence whose issue is more than 2 hours old with no probe answer recorded says so where I will see it. Per silence id the state is `unprobed`, then `reserved` once the reservation line is written, then `probed` once the answer line is written, then `commented` once the answer is on the issue; `probed` is final for the X attempt, and a new silence id starts at `unprobed` again.
