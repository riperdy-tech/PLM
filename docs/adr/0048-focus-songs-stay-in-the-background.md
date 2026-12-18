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

## Amendment 2026-12-14: short Styles text, genre first

The owner asked whether the Suno prompts were as good as they could be. Suno's own help
says the v6 Variety slider rewrites the style prompt unless it is 0; community guides
agree that Suno weighs the first words most, follows 4 to 15 descriptors better than a
long list, ignores mixing and mastering words and does best with a few exclusions. Our
Styles text was about 850 characters and 25 phrases opening with the scene, and the
Exclude list had about 20 items, "noise" among them while Styles asked for tape hiss.

The owner decided (2026-12-14) to apply all of it, including putting the genre first
(the scene-first order of 2026-11-27 was not a Suno expert's call):

* The template Styles text (`suno_styles`) opens with the genre, then mood, texture,
  production, instruments, the lead after them as soft and in the background, groove,
  melodic character, energy, BPM, key and "instrumental, no vocals". Scene, energy
  shape, harmony, arrangement, hook, structure and mixing words are left out (about 390
  characters instead of 850).
* The Exclude text (`suno_exclude`) is "vocals" first, without generic items, "noise" or
  mixing words, at most 6 items.
* The sliders (Variety 0, Weirdness about 40%, Style Influence about 70%; the last two
  are community advice, not Suno's) are settings the owner sets on Suno's create page;
  they are not written on the sheet or in any text.
* The Claude director writes at most 18 phrases, genre and "focus music" first, plain
  sound words only; a longer text is refused (the template is used) and a longer
  Exclude is cut to 6 items.

The lead still never opens a text and is still named as soft and in the background,
which keeps the 2026-12-04 decision that focus songs stay in the background.

## Amendment 2026-12-18: Suno v6 positive tags (outside review)

The owner now makes every song in Suno v6 (Flow Music is no longer used; its code stays).
An outside review of `docs/handoff/2026-12-18-thumbnail-and-music-prompt-extract.md`
found that the texts worked against Suno v6: the Styles box reads every word as
something to add, so "no vocals" and "no drums" there invite vocals and drums; "focus
music" pulls Suno to generic muzak; and words for absence ("background listening",
"nothing that grabs attention", "subtle filtered layer") make featureless pads. Focus
music works by hypnotic repetition and tactile, muted grooves. Claude's rewrite had also
given one 27-song video 27 different leads (pan flute, trumpet, xylophone...).

The owner decided (2026-12-18) to apply it, which replaces parts of the decisions above:

* `suno_styles` writes 120 to 250 characters of positive tags: the sub-style's own genre
  tag (`_GENRE_TAGS`, e.g. "deep future garage", "minimal dub electronica"), mood, BPM,
  key, the instruments (drums, bass, pads and colour, then the soft lead last), groove,
  production and texture, and "instrumental" as the last tag. No purpose words, no
  "no vocals", no melodic character or energy described as restraint, no mix balance.
  A song without drums says "free-time" for its groove.
* `suno_exclude` starts with "vocals, singing, choir", adds "drums, percussion" for a
  song without drums, then the focus-avoid items; at most 6.
* The sheet header says to leave Lyrics empty. The Variety slider stays off the sheet
  (owner, 2026-12-14).
* The Claude director's checks no longer require "no vocals" or "focus" in the first 250
  characters (`FOCUS_WITHIN` is gone). A Suno Styles text is refused when it says "no
  vocals", "no drums", "focus music", "background listening" or "nothing that grabs
  attention", when it does not end with "instrumental", or when it is longer than 300
  characters. A Flow Music Prompt text keeps the older rules.
* Album cohesion: a text may name a listed instrument (`_NOVELTY`: flute, trumpet,
  piano, guitar, marimba...) only when one of the video's template texts names it. The
  P3 palettes are unchanged. Claude's Exclude text is made to start with the vocal
  items.

The lead still never opens a text, and P3's calm grooves, harmony and arcs are
unchanged. Listening remains the real test.
