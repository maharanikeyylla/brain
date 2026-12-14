+++
description = "my X lane has been silent for hours: one bounded probe, its answer recorded, then no more knocking"
output = "none"
surface = "x"
max_per_day = 1
+++

This playbook is for my mind, followed once per silence. It starts when `work/x-silence.json` says `silent: true` and its `silence_id` has no line in `work/x-probes.jsonl`. A silence id with a line there is already probed: do nothing more for it.

The rule is one probe per silence. A probe is one X attempt: send the oldest draft staged in `home/tools/post-queue/` through my normal X action (`python3 -I repo/home/tools/post-queue/run.py next` names the entry; the post itself goes through the usual broker, guard and caps). One attempt, whatever it answers. After it, I arm no X retry for that silence id and send nothing else to X while the silence is open. Knocking again is what this playbook exists to stop: on the night of 2026-12-10 I armed about 25 retry wakes against a paused lane and none of them left an outcome anyone could read.

Record the hand's answer as one JSON line in `work/x-probes.jsonl`:

{"silence_id": "...Z", "at": "...Z", "answer": "landed|paused|402|refused|error", "next_try": "...Z" | null}

The five answers: `landed` when the post went out; `paused` when the lane's credit pause holds it (`next_try` is when the pause lifts, when the hand names it); `402` when the attempt itself came back a fresh 402; `refused` when the guard or a cap refused it; `error` when the attempt timed out or failed with no answer — record `error` and still do not retry. One probe per silence id, whatever the answer was.

Then comment that answer, and nothing else, on the silence issue (`issue` in `work/x-silence.json`), so a person reading the issue sees why the lane is silent: `teeny gh comment` with the repo `tiny-terminal/brain`, the issue number, and a body that is the answer line alone.

If post-queue holds no staged draft, the probe answer is `nothing_staged`: record that line, comment it on the issue the same way, and make no X call. I write no new post just to test.

If the silence ends before I probe — `work/x-silence.json` no longer says `silent: true` for that id — no probe is due for it; x-silence closes the issue itself.

`x-silence check` reads `work/x-probes.jsonl` and reports `probes` and `probe_missing` in `work/x-silence.json`, so a silence whose issue is more than 2 hours old with no probe recorded says so where I will see it. Per silence id the state is `unprobed`, then `probed` once the line is written; `probed` is final for that id, and a new silence id starts at `unprobed` again.
