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

## Amendment 2026-12-21: Gemini's review of project #24

The owner had Gemini review #24's prompts. These points are now checked in code
(`director.py`):

* Songs, for any video:
  * no synth chops (Suno v6 turns future garage's chops into vocal snippets). P3's
    `pitched_synth_chops` lead is now `filtered_synth_stabs` (arrangement policy v12);
  * no light or picture words (glowing, frosted, candlelit, -lit, amber) unless the
    template has them, because Suno answers to sound words.
* Songs, for a winter theme:
  * exactly one bell sound per song. A template's bell synth counts as one, and so does
    each part of "music-box chime";
  * no sleigh bells or chimes in a song that excludes drums and percussion;
  * no music box in a major key (it drifts into a lullaby);
  * Exclude gets "christmas carol, jingle" after the vocal (and drum) items.
* Pictures:
  * no music genre named in a scene;
  * never rain and snow together (it renders as slush).
* Pictures, asked of Claude only (not checked in code):
  * lights and decorations stay out of the text zone, which is the whole upper third for
    `top`;
  * the festive cue must read at phone size (a small lit tree, not only a wreath);
  * phrases prefer a broad use word (FOCUS, WORK, STUDY).

## Amendment 2 (2026-12-21): Christmas-first pivot, warm holiday thumbnails, and Suno v6 bracket-only Lyrics

After testing Project #24's first revised song prompt in Suno v6, the owner reported
two concrete findings:

1. The "subtle festive" prompt sounded ~99% original / ~1% bells — not unmistakably
   Christmas. The owner pivoted: **Christmas/holiday is the primary base ingredient,
   cooked in our futuristic, sleek, chill electronic style** (not a 1% garnish).
2. Clips around 2:30 sounded repetitive with empty Lyrics. Testing sliders found
   **Weirdness 30%, Style Influence 60%, Variety OFF** with a **tailored bracket-only
   Lyrics structure** (zero spoken words; vocals stay in Exclude) gave the best result.
3. Thumbnails should be **warm, unmistakably Christmasy** — never cold or dark.

Changes enacted at the engine level:

* **P4 (`suno_manual.py`):**
  * `suno_lyrics(request)` builds a tailored 6-line bracket-only section structure
    (`[Intro: ...]`, `[Verse: ...]`, `[Chorus: ...]`, `[Bridge: ...]`, `[Verse: ...]`,
    `[Outro: ...]`) for every instrumental Suno song (free-time with no drum words on
    drumless songs).
  * Sheet header now states: Suno Advanced mode (Weirdness 30%, Style Influence 60%,
    Variety OFF), turn Instrumental OFF, paste bracket-only Lyrics into Lyrics.
* **Studio (`studio.py`, `live.js`):**
  * `song_fields` parses multi-line bracket-only `Lyrics` blocks into their own field
    with a `Copy Lyrics` button.
  * Songs section shows the Suno v6 slider hint when a sheet targets Suno.
* **Director (`director.py`):**
  * `THEME_EXCLUDES` is now `("loud brass", "cheesy pop")` (dropped `"christmas carol",
    "jingle"` so Suno v6 does not suppress warm holiday chord progressions).
  * `SEASONAL_SOUNDS` now includes warm holiday keys (`rhodes`, `piano`, `vibraphone`,
    `harp`, `organ`) alongside bells (`celesta`, `celeste`, `glockenspiel`, `music box`).
  * `styles_problem` under a winter/Christmas theme requires a theme word in the first
    120 characters and 1 to 2 bell sounds per song.
  * `lyrics_problem` enforces 4–8 strictly `[...]` lines, at least 3 distinct section
    names, no vocals, no synth chops, no URLs/artists, and no drum/percussion/bell-percussion
    words on drumless songs.
  * `WINTER_SCENE`, `ART_SYSTEM`, and `theme_problem` require both a prominent warm
    Christmas cue (lit decorated tree, string lights, garland, ornaments, or fireplace)
    and warm/golden/amber/cozy lighting — cold or dark holiday scenes are refused.

## Amendment 3 (2026-12-21): 5-lane playlist variety blueprint, diversity gate, and 2×10 chunking

Listening across all 20 songs of Project #24 showed low playlist-level variety: 14/20
opened with `christmas future garage`, 6/20 with `future garage christmas`, 20/20 used
sub bass + bells, 12/20 reused `warm cozy holiday reverb`, and 19/20 shared one
Verse/Chorus/Bridge skeleton.

Changes enacted at the engine level (`director.py`):

* **5-lane deterministic blueprint (`playlist_blueprint`):** rotates every song across 5
  cohesive deep-focus electronic lanes (no back-to-back lane repeats), alternating dry
  close-mic, tape saturation, dub echo, intimate room, and wide hall spaces:
  `future_garage_chill`, `analog_synthwave_chill`, `ambient_space_synth`,
  `minimal_dub_pulse`, and `electronic_jazz_chill`.
* **Lane instruments (`LANE_INSTRUMENTS`):** `rhodes`, `piano`, `vibraphone`, `harp`,
  `guitar`, `organ` are allowed across lanes; novelty instruments (`trumpet`, `pan flute`,
  `saxophone`, `banjo`, etc.) remain blocked.
* **Bell ear-relief split (winter/Christmas theme):** ~65% of tracks carry 1–2 festive
  bells (`bell_role: "bell"`); ~35% carry zero bells (`bell_role: "warm_harmony"`,
  enforced via `require_bell=False`) using warm holiday chords, Rhodes/piano, soft
  strings, or harp instead.
* **5 distinct `Lyrics` arrangement arcs (`_LYRICS_ARCS`):** rotated with no adjacent
  repeats so tracks stop reusing one boilerplate `[Bridge: ...]` shape.
* **Playlist-level diversity gate (`album_variety_problems`):** enforces no adjacent
  duplicate opening genres, max 25% share per opening genre, max 30% share per repeated
  non-exempt tag, and max 40% share per `Lyrics` section sequence.
* **Chunked generation + repair:** `BATCH_SIZE = 10` splits 20-song albums into 2×10
  calls passing previously accepted songs (`already_in_this_album`) to later batches,
  plus at most 1 automatic repair call for refused/flagged stems.
* **Tempo ceiling unchanged:** ADR-0048's `<= 96 BPM` cap remains strictly enforced (no
  raise to 102 BPM).
* **Sub-style-scoped lanes (`_SUBSTYLE_LANES`, 2026-12-21 follow-up):** the 5 lanes are
  now defined separately for each of the 9 focus sub-styles (resolved by canonical ID or
  display label from `Brief.direction["subgenre"]` / `sub_style`), so different videos
  keep distinct video-to-video identity and P2 per-sub-style learning while every single
  playlist still rotates across 5 contrasting rhythm/bass/space/`Lyrics` arcs. Under a
  winter/Christmas theme, `"christmas "` is prefixed onto each sub-style's own lane
  openings.
