# ADR-0048: Focus songs stay in the background

- Status: accepted (owner, 2026-12-04)
- Related: ADR-0044 (identity; amends its tempo range), ADR-0047 (style scores),
  variety plan 2026-11-28 (Claude director)

## Context

The owner played `trk_e40a5c47edb25b0b-v1` (run `59f18b9e`) and heard a melody, not
focus music. A trace found four causes that stack:

1. **Claude's song texts put the melody first.** `SONGS_SYSTEM` told Claude to open every
   text with "its lead, texture, groove or scene". All 13 texts it wrote for the run
   opened with a lead instrument ("soft vibraphone shimmer", "harp pluck lead", "pluck
   arpeggio", "chorused electric guitar line") and none kept "focus music". The tool weighs
   the first words most. `styles_problem` checked facts, vocals and moods, not this.
2. **The template asked for melody.** For focus tracks only `melodic_motion` came from a
   focus set; `harmonic_motion` and `arrangement_arc` came from the general patterns
   ("melody-first opening", "delayed lead entry, late lift", "call-and-response"). The
   sheet read "melody: ..., arrangement: melody-first opening" against an Exclude of
   "prominent lead melody", and named the lead before the texture.
3. **The style came from one video's click rate.** Claude's brief picked
   restrained_retro_future for "8.93% CTR (vs 1.92% median)": one video, 56 impressions.
4. **106 BPM.** The sub-style ranges reached 104-108 BPM.

## Decision

- Claude's song texts open with the background bed (pads, texture, atmosphere, scene),
  say "focus music" early and name the lead once, after the bed, as soft. Code refuses a
  text (the song keeps the template text) that does not say "focus" in its first 250
  characters, has a lead/melody/arpeggio/riff/hook word in its first phrase, or asks for
  a melody-first opening, a catchy, soaring or prominent melody, or a hook-driven song.
- P3 arrangement v11: focus tracks take harmony and arrangement arcs from focus-only sets,
  and a busy groove becomes a calm one. P4 names texture and scene before the lead; the
  Suno phrase "melody: ..." reads "background motif: ...".
- The brief reads `style_scores` (ADR-0047's impression-weighted ratio per sub-style) and
  is told that a video under 1,000 impressions proves nothing.
- Focus tempo: every sub-style template tops out at 96 BPM (targets 74-92, all distinct);
  treatments stay inside 70-100. This narrows ADR-0044 decision 2 (70-110).

## Limits

The opening check is a word list: a first phrase can still name an instrument that
carries a tune without one of its words ("vintage string synth swell"). The system prompt
asks for the bed first; listening is the real test.
