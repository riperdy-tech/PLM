# Variety and AI direction: research and plan (2026-11-28)

Goal: every video clearly different from the last ones **within** focus music (ADR-0044), and the
channel steering itself from its own results, with Claude Sonnet used sparingly at the points
that need judgment. Research: three read-only reviews of the code on `review/r6-live-adapters`
at `fb1e735` (video history, audio level, decision points). File references are in the
findings; this document keeps the conclusions.

## Principles

1. **Measure and gate with code; judge with AI.** Distances, thresholds, identity rules and
   blocking stay deterministic (DSP, enums, the existing checks). Sonnet only *chooses or
   writes* inside those bounds and explains what the numbers mean.
2. **AI runs at the edge, writes once.** Claude is called from the host Studio (Claude Code
   CLI, `--json-schema`), never inside P3/P6/P7 code that Temporal replays. Its answer is
   stored in the artifact with `written_by`, the template it replaced, model and time, and
   replayed from there (the director's pattern).
3. **Never blocks a run.** Every AI step has a template fallback, a timeout and a reason in
   `data/director/log.jsonl`.
4. **The owner keeps the last word** on style, the picture and the title; AI proposes, the
   Studio shows why.
5. **Small, few calls.** Target ≤ 6 Sonnet calls per video plus one daily digest; a daily cap.

## What the research found (ranked)

### Video to video
1. **History is short and inconsistent.** Sub-style is remembered for 2 videos, world 3,
   sound 5, titles 10. Studio and P3 count every experiment (cancelled runs included, no
   brand filter); P2 counts only autonomous directives; P6 its own packages. Nothing looks
   across the whole catalog except exact-recording reuse.
2. **Several choices are constant.** Under the owner's hand-made-song mode P3 designs only the
   control package, so thumbnail style, motion profile and title type are the same every
   video; the "concept" string is the same pattern for every focus video, and P6's concept
   check is really a title check.
3. **Song content is not compared across videos.** Lead, texture, energy shape, mood and tempo
   per song are stored (`track_specs.spec_json`) but each video is seeded on its own; two
   videos in one sub-style can share combinations.
4. **Titles pass when they look alike.** Six formats with swapped activity words; the check
   counts word differences (≥ 2 passes), so near-identical titles pass. Edited titles are
   never re-checked.
5. **Thumbnail prompts ignore history**, the title and the sub-style; overlay texts repeat.
6. **The catalog query fails beyond 100 packages** (`album_catalog_scope_incomplete`).

### Audio
7. **One coarse sound measure.** A cross-video check exists (album-average spectral signature
   vs the last 5 videos, warning at cosine 0.94), but it rests on four 0.19 s snapshots per
   song (~0.75 s of audio), averages whole albums, and only warns.
8. **Rich features are thrown away or diagnostic-only.** P6 computes key and energy (kept only
   inside one video's report); the contrast probe's rhythm, pitch-movement and energy-shape
   vectors run only in offline tools; nothing is stored per song.
9. **Sequencing pulls toward sameness.** Its cost rewards smooth key/BPM/energy transitions and
   has no term that keeps similar-sounding songs apart.
10. **Thresholds are untuned.** 0.94 and 0.998 are not fitted to labelled pairs; the listening-
    review tools exist but are unused.

### Decisions and feedback
11. **Performance reaches almost nothing.** CTR is not in the database (the reach job writes a
    JSON cache and a markdown report nobody reads); retention is only in a diagnostic script;
    the daily report's verdicts (packaging / content / starved / double-down) feed no decision.
    Only P2's bandit learns, from a reward without CTR or retention.
12. **The owner's notes are lost.** Studio notes (new-art requests, replace-song reasons, title
    edits) are displayed but never reach the next prompt, art brief or title.
13. **High-value AI gaps:** YouTube titles and description (fixed skeletons), thumbnail art
    prompts, the video's brief (world, picture style, concept) and a reflection step that turns
    results into the next video's direction. Low value: tags, P2 explanation text, QA audio
    verdicts (need ears).
14. **Director weaknesses:** a transient failure (usage limit, timeout) closes a song record for
    good; the style suggestion is lost on every Studio restart; no daily cap or token log; it
    never sees retention, CTR, notes or the sound report.

## Plan

### Phase 1: one channel memory, real measurements (code, no AI)

**1.1 Channel memory (one history source).**
A `channel_memory` read model: one row per **uploaded** video of the brand (P7 publication
record as the anchor), with its sub-style, world, thumbnail style, title(s), concept, per-song
arrangement (lead, texture, energy shape, mood, tempo, key), sound fingerprint (1.3), YouTube
results (views, average view duration, % viewed, impressions, CTR) and the owner's notes.
Every history consumer reads it: P2 sub-style memory, P3 world/palette choice, P6 variation
check, Studio Start, the director. Windows become settings (defaults: sub-style 3, world 5,
arrangement combos 8, titles 20, sound 10). Fixes the drift between sources and the
cancelled-run noise.

**1.2 Performance into the database.** Store the reach job's impressions and CTR, and the
retention summary (average % viewed, 30 s survival), per video and day, next to
`analytics.video_metrics`. The daily report's verdicts become a stored row per video.

**1.3 Per-song audio features.** A `song_audio_features` table keyed by WAV SHA-256 and
extractor version, filled when P4 imports a song (and once for every past song from MinIO):
the existing texture signature, the contrast probe's rhythm / pitch-movement / energy-shape
vectors, MFCC mean and spread, spectral centroid / rolloff / flatness, onset density, a
12-value chroma, BPM, key, energy. A few kB per song. A video's **sound fingerprint** is the
mean and spread of its songs plus the song-to-song similarity matrix.

**1.4 Cross-video checks on substance.**
- Song level: each new song's distance to its nearest song in the last N videos; warn at a
  high percentile of the channel's own distance distribution (not a fixed number); block only
  near-copies (as today).
- Arrangement level: P3 avoids (lead, texture, energy shape) combinations used in the last N
  videos of the same sub-style (from 1.1), not only within the video.
- Title check: compare normalised word sets *and* the format skeleton; re-check edited titles.
- Thumbnail: perceptual hash vs the last N thumbnails (warn).

**1.5 Rotate what is constant.** Under manual supply, P3 rotates thumbnail style, motion
profile and title type from history (least recently used), and builds a real concept from
the video's sub-style, world and scene instead of the fixed pattern.

**1.6 Sequencing contrast.** Add a term that penalises adjacent songs whose features are too
close (from 1.3), weighted so smooth transitions still win when songs are distinct.

**1.7 Housekeeping.** Lift the 100-package catalog limit (page it); persist the director's
style suggestion to disk; daily Claude call cap and token log; retry a director record that
fell back for a *transient* reason.

### Phase 2: Sonnet where judgment is needed (bounded, stored once)

Each step: one call, JSON schema, code validation, template fallback, owner sees and can
change it.

| # | Step | When | Claude sees | Claude decides (bounds) | Guard |
|---|---|---|---|---|---|
| 2.1 | **Video brief** (extends today's style suggestion) | Start | channel memory (last 10 videos, their results and verdicts), owner notes, P2's available styles and their cooling | sub-style suggestion; world, thumbnail style, motion profile from P3's allowed lists; a one-sentence concept; what to do differently from the last videos | enums; P3's recent-world and combo rules; owner confirms on the Start card; P2 still decides when the owner leaves "P2 picks" |
| 2.2 | **Song prompts** (exists) | song step | + the video brief, last videos' sound findings (1.4: "pads and tempo too close to video N"), notes | per-song wording (as today) | today's checks |
| 2.3 | **Titles A/B/C and description lines** | package review | brief, title history and CTR of past titles, packaging verdicts, notes | three titles and the first two description lines | ≤ 100 chars, genre word, no artist/hook words, new title check (1.4), tracklist and chapters untouched; owner picks or edits |
| 2.4 | **Thumbnail art prompts** | art step | title, world, sub-style, last thumbnails' styles/texts, new-art notes | three art prompts (style from the guide, overlay ≤ 3 words) | guide's rules appended unchanged; thumbnail hash check (1.4) |
| 2.5 | **Reflection** (closes the loop) | daily, after the report | each live video's results vs the channel's own baseline, verdicts, sound fingerprints, briefs | a short "next videos should…" note (keep / change, with evidence) stored in channel memory | read-only; feeds 2.1 as advice; never changes P2's reward |
| 2.6 | **QA hold summary** (low) | when P5 holds | the hold's measurements | a plain explanation and what to listen for | never clears a hold |
| 2.7 | **P1 search terms** (med, later) | weekly | P1's observations | new seed queries | the existing `validate_candidate_seed`, max 25, lineage stored |

Not for AI: tempo, key, length, vocal mode, sequencing, thresholds, holds, P2's statistics.

### Phase 3: tune with ears

Use the existing listening-review tools: the owner labels ~40 song pairs (similar / different
by rhythm, melody, instruments, structure); fit the warning percentiles and the sequencing
weight to the labels; Sonnet summarises the labels into rules of thumb for 2.2.

Built 2026-11-29. The owner opens **Studio → "Listen and label song pairs"** (`#studio/listen`):
pairs of songs from uploaded or ready videos, stratified near / middle / far and within / across
videos (`media_factory.audio.pair_listening`), distances hidden; answers go to
`data/listening-labels.json` (append-only, `PLM_LISTENING_LABELS_FILE`). `plm media
fit-sound-policy` reports the fit (Youden threshold, leave-one-out and untuned accuracy) and
`--apply` (30+ labels) writes `data/sound-policy.json` (`PLM_SOUND_POLICY_FILE`, format in
`media_factory.playlist.sound_policy`), which P6 loads at each assembly; its version is in the
render report. `label_summary_facts()` gives the per-aspect counts for the director.

## Order and size

| Step | Size | Depends on |
|---|---|---|
| 1.1 channel memory + 1.7 housekeeping | M | — |
| 1.2 performance into DB | S | — |
| 1.3 per-song features + backfill | M | — |
| 1.4 cross-video checks | M | 1.1, 1.3 |
| 1.5 rotations + concept | S | 1.1 |
| 1.6 sequencing contrast | S | 1.3 |
| 2.1 video brief | M | 1.1, 1.2 |
| 2.2 prompts enrichment | S | 1.4, 2.1 |
| 2.3 titles / description | M | 1.4 |
| 2.4 thumbnail art prompts | S | 1.1 |
| 2.5 reflection | M | 1.2, 1.1 |
| 2.6, 2.7, Phase 3 | S each | — |

1.1, 1.2 and 1.3 are independent and can run in parallel; Phase 2 starts once 1.1 lands.
Schema changes (1.1 may be a view; 1.2 and 1.3 need tables) go through `plm migrate
--approved-backup` after a backup.

## How we will know it works

- Cross-video: the new video's nearest-song distance percentile and album similarity vs the
  last 10 (target: no warning in normal runs); no repeated (lead, texture, energy) combos
  within the window; title skeleton repeats in the last 20 = 0.
- Results: CTR and average % viewed vs the channel's own median, per video, trending up.
- Effort: how often the owner edits Claude's titles, prompts or art prompts (should fall).
- Cost: Sonnet calls per video ≤ 6, failures fall back with a logged reason.

## Decisions for the owner

1. Windows for "recent" (defaults above).
2. Whether the sound check may **block** an upload above a percentile, or only warn.
3. Whether 2.1's brief applies automatically when you leave everything to P2, or always waits
   for your click.
4. Daily Claude call cap (suggested 40).

## Status (2026-11-29)

All three phases are built, tested (CI green at `193fe90`: unit, integration, Windows, Gate R5)
and live:

- **Phase 1:** channel memory (`plm_platform/channel_memory.py`) feeds P2, P3, P6, the Studio
  and the director; reach/CTR, retention and verdicts are stored per video and day (0044b);
  457 of 462 stored songs have measured features (0044c, backfilled; 5 have no audio left);
  song- and album-level checks against the last 10 videos warn at the 99th percentile;
  P3 avoids recent arrangement combos and rotates thumbnail style, motion and title type;
  titles are compared by format; thumbnails by perceptual hash; sequencing keeps
  near-identical songs apart. Migrated with a restore-verified backup
  (`local_plm_20261128T161901Z_29bfbfbbf018`).
- **Phase 2:** the Start card's Claude brief (style, world, thumbnail style, motion, concept,
  what to change), the song prompts with sound findings and notes, title options and
  description lines at review, thumbnail prompts with history and notes, plain-words QA hold
  summaries, the daily "next videos should…" reflection, and `plm studio propose-seeds`;
  daily call cap 40, persistent cache, transient failures retried.
- **Phase 3:** the Studio's "Listen and label song pairs" page and
  `plm media fit-sound-policy`. **Owner action:** label at least 30 pairs (40 offered), then
  run `plm media fit-sound-policy --apply` (or ask Claude Code); until then the defaults stay.

CTR and retention reach the brief and the reflection once the daily channel report runs
with the new tables (it stores them from its next run).
