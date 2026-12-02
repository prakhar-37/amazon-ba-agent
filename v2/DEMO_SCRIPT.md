# Two-minute demo script

Speak at a normal pace (about 150 words a minute). Everything below was measured on real Haiku 5.5
runs; the numbers on screen come from the saved runs, not from this script.

**Set up:** `uv run streamlit run app\streamlit_app.py`, computer plugged in and set not to sleep.
Open **Recorded runs**. If the network is poor, stay on recorded runs throughout.

## 0:00 to 0:25: the live question

*Live tab, switch Live mode on, class "Let the lead choose", question:*
"Monday brief: what changed in Electronics reviews in Q4 2022, and what needs attention first?" *Press Run.*

> "This is an analyst made of agents. A lead agent reads the question, picks one of five question
> types, and hands work to specialists. It never touches the data itself."

*A live run takes about a minute and costs about two cents. If it is slow, switch to the recorded
Monday brief and press Replay at 4x: same screen.*

## 0:25 to 1:00: the agent web and spawn log

*Point at the web while it runs.*

> "Pulsing means running now. The lead waits while a complaints analyst and a trends analyst work in
> parallel. Each data server lights up when it is called. The SQL analyst is greyed out: a Monday
> brief does not use it. Then the writer takes over."

*Point at a red BLOCKED line in the spawn log, if one appears.*

> "The lead is never allowed to query data. In every run so far it made zero data calls, and when
> something tries, a rule blocks it and logs it."

## 1:00 to 1:20: the trace

*Open Raw trace and Plan and findings for a recorded run.*

> "Every call is recorded. The writer sees only the analysts' saved findings, and a check confirms
> every number on the page appears in them."

## 1:20 to 1:40: the eval table

> "Ten test questions, two per question type, one run each. First round: one of ten passed. After
> fixing what the failures showed, ten of ten. That is the same ten questions, so it says little
> about new ones, and the judges are not yet checked against human labels."

## 1:40 to 2:00: one failure found and fixed

> "The biggest first-round failure was mine. In five of ten runs the lead asked an analyst for a
> second round of work, and that work vanished: the agent's tooling will not overwrite a file it has
> not read, and my guard allowed only one filename per analyst. The numbers reached the page unsaved,
> and the number check caught all three cases. The fix was one extra findings file per analyst.
> Afterwards six follow-up files were saved and no page had an untraceable number."

> "Passing is not correctness: a spot check still found two wrong claims that every check missed. I
> list them in the README rather than hide them."

## If asked

- **Cost:** about $0.01 to $0.04 per question on Haiku. Opus runs are not measured yet.
- **Data:** 500,000 Electronics reviews to 20 March 2023, not a random sample, no sales figures.
- **Why not one agent?** Parallel specialists finish in about a minute, and each can be limited to
  its own data tools.
