# PLM: read this first, every session

## The goal

Make money from the YouTube channel **Deep Current FM** (@deepcurrentFM). That means
reaching **the widest possible audience**: anyone who wants calm background music while
they study, work, read or write. More people clicking and listening gives more views and
watch hours, which leads to the YouTube Partner Program and ad revenue.

Judge every choice by one question: **will more people click and keep listening?** This
applies to titles, thumbnails, descriptions, music style, and what to build or fix next.
The engineering pipeline is a means to that end, not the goal.

## What the owner has decided (do not re-litigate)

- **Speak to everyone.** Titles and thumbnail text use broad words such as Deep Focus,
  Study, Work, Reading or Concentration. Never use a narrow activity most viewers don't
  do (coding, programming, night shift). Never put the length ("2 Hours", "48 Minutes")
  or "No Lyrics" / "No Vocals" in a title, because viewers already see the length. Code
  enforces this in `media_factory.metadata.packaging` and in `title_problem` in
  `plm_platform.dashboard.director_packaging`.
- **Thumbnails must catch the eye.** Use big bold text, bright colour and one clear
  subject. The old style (thin spaced letters, a dim empty room) got about 2% clicks.
  Always show the owner a thumbnail before it goes live.
- **Channel identity:** instrumental deep-focus electronic (ADR-0044). No lo-fi, no
  sleep or meditation words.
- **Avoid a templated look.** YouTube's Partner Program review looks for mass-produced
  content. Vary the description text and never repeat a song name across the channel.
- **The owner must approve each time** for any paid call, upload or publish, and for any
  change to public text or images. Pushes and merges to the working branch are
  pre-approved; never force-push.
- **Check before building.** Read `docs/STATUS.md` and the existing scripts first, so
  that nothing already there gets rebuilt.

## Where things are

- What works today: `docs/STATUS.md`. Decisions: `docs/adr/`.
- Daily channel numbers: `scripts/channel_daily_report.py` writes to
  `data/analytics-reports/<date>.md`.
- The Studio (the owner's control panel) runs at http://127.0.0.1:8000.
