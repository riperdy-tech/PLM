# ADR-0050: An owner theme per video (seasonal colour inside the focus identity)

**Status:** accepted (owner, 2026-12-21)

## Context

The owner wanted the next video to carry "a bit of Christmas-like, year-end vibe". The
channel identity stays instrumental deep-focus electronic (ADR-0044), and the songs stay
in the background (ADR-0048). The owner chose (2026-12-21):

* music: subtle festive. The deep-focus sound stays, with one soft seasonal sound per
  song at most;
* titles: one of the three Test & Compare titles says Christmas, two say Winter;
* pictures: festive cues in all three (snow, string lights, a small tree or wreath),
  still one subject and bold text, no Santa or cartoon style;
* a reusable Theme box at Start, not a one-off.

## Decision

* Start has an optional Theme box (at most 60 characters). The Studio keeps it per run
  in the director's cache (`themes`), shows it on the project page, and passes it to
  Claude's song, picture and title requests. With no theme nothing changes.
* Songs: the request says to keep the sound and let the theme show as colour. For a
  winter, Christmas or year-end theme, `styles_problem` lets a song name one of
  `SEASONAL_SOUNDS` (celesta, glockenspiel, music box) that no template has. Two such
  sounds in one song are refused, and so is any other new instrument.
* Pictures: `ART_SYSTEM` has an OWNER THEME rule (setting and light, no Santa or
  clip-art, the phrase stays about focus or work). For a winter, Christmas or year-end
  theme the code checks it too (owner 2026-12-21, "make sure the images are also
  reflecting theme"): `theme_problem` refuses a scene with no snow, string lights, tree,
  wreath or similar, and a template prompt kept instead gets `WINTER_SCENE` added.
* Picture prompts from the start (owner 2026-12-21: no need to wait for the songs):
  at the songs step the Studio writes the run's picture job in
  `<art inbox>/early_<experiment id>/` (`early_art.py`), Claude writes its prompts, and
  the owner can save A, B and C there while making the songs. When P6 asks for the
  pictures, the job, the images and the pick move into the package's folder (P6's own
  job kept as `p6-job.json`), and the owner only picks the picture the video shows.
* Titles: `PACKAGING_SYSTEM` asks for exactly one title with the theme's strongest
  search word and two with a lasting word. All the usual title checks still apply.

## Consequences

A seasonal video reaches holiday searches and still works as focus music after the
holiday. The title split is asked of Claude, not checked in code; the owner sees and
can edit every title and picture before anything is published.
