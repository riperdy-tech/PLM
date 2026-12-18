# Deep Current FM: how the thumbnail and music prompts are made (extract for outside review)

Prepared 2026-12-18 from the project's code (branch `review/r6-live-adapters`, commit `3ab6e3b`).
This file is self-contained: it explains the channel, the results so far, everything the owner
has rejected, and then gives the code and data that write the prompts, verbatim.

**What I want from you (the reviewing AI):** the prompts this system writes produce thumbnails
nobody clicks and music that is fine but generic. Read Parts 1–5, then:

1. **Thumbnails.** Say concretely why the current approach produces unclickable images, and
   design a better one: what the image prompts should ask for, with 5–10 complete example
   prompts for Nano Banana Pro (Google's image model) that you would bet on. Say what the
   text overlay should be, and whether it belongs in the image prompt or should be added
   afterwards.
2. **Rules.** Rewrite `styles.json` (looks, prompts, typography, phrases, rules) and the art
   director's system prompt (`ART_SYSTEM`), or say what should replace them.
3. **Music.** Critique the song-prompt chain (sub-style template → arrangement palette →
   P4 prompt → Suno/Flow text → Claude rewrite). Give better Suno "Styles" texts and Flow
   Music prompts for 3 sub-styles that would stand out in the focus-music niche, within the
   hard rules below.
4. **Process.** Point out anything structural that makes the output generic (e.g. too many
   rules, rules that fight each other, a missing input such as images of what wins).

Be specific and opinionated; the owner wants bold, eye-catching results, not safe ones.

---

# Part 1. The channel

- **Channel:** Deep Current FM (`@deepcurrentfm`, YouTube channel `UC3Ps0F0z8Mw9ftakIcZ1cWA`).
  Renamed in Nov 2026 from an old lo-fi channel. 7 subscribers, 9 public videos, about 530
  views in total (mid-December 2026).
- **Content:** long instrumental focus-music playlists (about 25–105 minutes; 7–16 songs each,
  about 3.5 minutes per song, crossfaded) for studying and working. The picture is one still
  image for the whole video (no animation, no waveform).
- **Goal (owner, 2026-12-14):** money through the **widest audience**: anyone studying,
  working, reading or writing. Judge every title, thumbnail and style by "will more people
  click and listen?". Titles: broad words; no length, no "No Lyrics", no narrow activities
  ("coding", "night shift").
- **Identity (ADR-0044, locked 2026-11-01):** instrumental deep-focus electronic music for work.
  Sub-styles (P3 templates, Part 5): future garage, soft cyber electronica, minimal pulse,
  ambient breakbeat, downtempo synth, deep-work chillstep, restrained retro-future, organic
  electronic, piano-synth concentration.
- **How things are made (manual by design):**
  - **Songs:** the owner pastes each song's text into Suno (Styles box) or Google Flow Music
    (Prompt box) by hand, downloads WAVs and uploads them in the dashboard. No paid music API.
  - **Images:** the owner pastes the three thumbnail prompts into **Nano Banana Pro** (Google AI
    Pro) and uploads the results. The chosen image A is also the video's picture.
  - **Uploads:** the pipeline uploads through the YouTube API after the owner approves in the
    Studio dashboard.

## Hard rules (keep these; everything else is open to change)

- **Music:** instrumental only, no vocals; tempo 70–110 BPM (half or double time included; P5
  rejects songs outside it); moods only focused, calm, dreamy, hopeful, uplifting; it must stay
  background music (no part should grab attention).
- **Claims:** nothing about brainwaves, Hz, ADHD, memory or health; no sleep, relaxation or
  meditation words.
- **Rights:** no artist names or "in the style of"; no real or famous people; nothing branded.
- **Thumbnails:** 16:9 and readable at phone size. Any text is short and about focus or work.

---

# Part 2. What the owner has rejected (in order)

1. **2026-11-04: P6's own Pillow-drawn thumbnail** (flat shapes): "clip-art, it will push
   everyone away". After this the owner makes every thumbnail with Nano Banana Pro from
   prompts the system writes.
2. **Style guide v1 images** (dark architect's studio, walls full of pinned sketches, a man at
   the desk, thin letter-spaced "DEEP WORK" / "QUIET FOCUS" across the picture): cluttered,
   dark, a person up close with text across him, and **A, B and C were three versions of one
   dark room with the same lettering**.
3. **Style guide v2** (minimal room, a window view filling about 70% of the frame, golden
   hour, text on the sky). The owner used it (video `4-F_qJAx_Y0`, "QUIET FOCUS" over a sea
   sunrise). It did not draw clicks (2.3% CTR).
4. **Phrases like "STILLNESS", "SILENT HOURS", "SLOW FOCUS":** read as sleep or meditation,
   not focus. Replaced with focus/work words.
5. **2026-12-14:** side by side with top search results, our thumbnails (thin spaced letters,
   dim empty room, no person) were the least eye-catching. Two live videos switched to the
   owner's own images with **bold "DEEP FOCUS" text** (Part 3.2; result due about 2026-12-21).
6. **2026-12-18 (now):** the latest three generated thumbnails "suck; even I wouldn't click",
   after the prompts had also been reviewed with Claude Opus and Sonnet. Both Claude models
   keep producing the same kind of prompt. The owner wants an outside view.

Images to attach when you send this file (they are not embedded here):

- `data/thumbnail_trends/2026-11-04/sheet.png`: the top 30 niche thumbnails (Part 3.3).
- `data/thumbnail_trends/2026-11-04/channels/icons_sheet.png`: their channel icons.
- `data/thumbnail_v1/`: the owner's own images (J1–J3, K1–K3) and the bold "DEEP FOCUS" drafts.
- `data/thumbnail-inbox/<package>/A.jpg, B.jpg, C.jpg`: the latest generated images.

---

# Part 3. Results so far (real YouTube data)

## 3.1 Daily channel report, 2026-12-17 (impressions, CTR, watch time)

Source: YouTube Reporting API (reach) + Analytics API, `scripts/channel_daily_report.py`.

Reach data: 212 daily rows. Thresholds are the growth spec's heuristics (recalibrate after ~30 videos).

| Video | Age (days) | Impressions | First week | CTR | Avg view (min) | Watch min / 1k impressions | Verdict | What to do |
|---|---|---|---|---|---|---|---|---|
| Retro Synth for Productivity \| 46 Minutes of Music for Study (sEdY60JjYKA) | 13 | 54 | 37 | 3.7% | 1.8 | 66.7 | **low_data** | under 1,000 impressions; too few to judge packaging or content |
| Deep Work Music \| Ambient Breakbeat for Studying & Writing (z25d8lDJtd8) | 19 | 961 | 880 | 1.4% | 5.4 | 73.0 | **low_data** | under 1,000 impressions; too few to judge packaging or content |
| Deep Focus Music for Studying & Work (KHF7fxxZaY4) | 24 | 2554 | 1281 | 2.0% | 8.2 | 163.7 | **packaging** | people who click stay, but few click; start a Test & Compare |
| Retro Synth Focus Music \| 104 Minutes for Writing & Programm (oERP1gTZo_E) | 31 | 69 | 25 | 7.2% | 12.1 | 876.8 | **starved** | YouTube barely showed it; rotate the series or scenario, check the variation gate |
| Calm Focus Music for Studying, Reading & Work (jCn1eokpryw) | 38 | 1314 | 1091 | 2.2% | 14.2 | 313.4 | **packaging** | people who click stay, but few click; start a Test & Compare |
| Quiet Focus at Sunrise — Focus Music for Deep Work & Coding (4-F_qJAx_Y0) | 42 | 652 | 581 | 2.3% | 9.5 | 218.6 | **low_data** | under 1,000 impressions; too few to judge packaging or content |
| Working Late at the Observatory — Focus Music for Writing &  (B-934wtOlQk) | 43 | 220 | 14 | 5.9% | 4.9 | 289.5 | **starved** | YouTube barely showed it; rotate the series or scenario, check the variation gate |
| Rainy Day Tapes: Cozy Lo-Fi for Late Nights & Rainy Days (aqTf6gzjsNI) | 57 | 47 | 9 | 4.3% | 2.5 | 106.4 | **low_data** | under 1,000 impressions; too few to judge packaging or content |
| Midnight Rain & Rhodes: Cozy Lo-Fi for Late Nights & Rainy D (lPYmaPHPQr4) | 59 | 53 | 15 | 13.2% | 5.3 | 700.0 | **starved** | YouTube barely showed it; rotate the series or scenario, check the variation gate |


## 3.2 The bold-thumbnail retest now running (2026-12-14)


Why: first-week CTR on the live videos was 1.2–2.3% and channel views fell to 0–5 a
day. Side by side with the top search results, our thumbnails (thin spaced letters, dim
empty room, no person) were the least eye-catching. The owner judged the same, and set
the rule that titles speak to everyone (no length, no "No Lyrics", no narrow activity
such as coding or night shift); see `CLAUDE.md`.

The art is the owner's own Nano Banana Pro images (`data/thumbnail_v1/K3`, `K1`), with
bold "DEEP FOCUS" text overlaid (`data/thumbnail_v1/drafts-v2/`). The owner saw both
before they went live.

| Video | Old title | New title | New thumbnail |
|---|---|---|---|
| `KHF7fxxZaY4` | Concentration Music: Downtempo Synth for Writing \| 48 Minutes, No Lyrics | Deep Focus Music for Studying & Work | K3 "DEEP FOCUS" (sunset desk, laptop) |
| `jCn1eokpryw` | Night Shift in the Server Hall — Focus Music for Deep Work & Reading | Calm Focus Music for Studying, Reading & Work | K1 "DEEP FOCUS" (writer at rainy window) |

Only the title and thumbnail changed; description, tags, category and languages were
sent back unchanged. The old snippets and thumbnails are backed up in
`data/thumbnail_v1/backup-2026-12-14/`. Both re-read from YouTube and match.

Check after about 7 days (around 2026-12-21): impressions and CTR of these two videos
against their first-week numbers (KHF7fxxZaY4: 1,281 impressions, 2.1%; jCn1eokpryw:
1,091 impressions, 2.2%). The video picture is still the old still; re-render it only if
the new thumbnail wins.


## 3.3 Niche benchmark: top 30 focus-music outliers (trend scan 2026-11-04)

Long-form (>= 20 min) videos from 8 focus-music searches, last 90 days, ranked by views per channel subscriber (subscribers floored at 1,000). The thumbnails themselves are in `data/thumbnail_trends/2026-11-04/sheet.png` (attach that image).

| # | Channel | Title | Views | Subs | Views/subs |
|---|---|---|---|---|---|
| 1 | Lunnimo | low cortisol LUNNIMO jazz in the urban quiet café / elegant jazz tones for work, study & d | 1418809 | 2910 | 487.6 |
| 2 | Work & Focus | Deep Work Music - Ambient Focus Music And Productivity Playlist For Deep Concentration | 373298 | 994 | 373.3 |
| 3 | DeepHertz | Memorize Faster — 14Hz Beta Binaural Beats for Extended Concentration / Smooth Wave (2 Hou | 439081 | 1700 | 258.3 |
| 4 | Work With Paul | Hyperfocus / LOCK IN for 3 Hours / Deep Work Study With Me (Pomodoro 50/10) | 4971293 | 21600 | 230.2 |
| 5 | Focus Engine | Deep Work - Ambient Focus Music And Deep Focus Music For Studying And Peak Productivity | 404734 | 1930 | 209.7 |
| 6 | Ambiwork HD | Mind Flow Music / Enter Deep Focus & Forget the Distractions | 647866 | 3200 | 202.5 |
| 7 | Focus Music | Coding Focus Music To Enhance Programming Flow - Cinematic Ambient For Deep Concentration  | 130427 | 1240 | 105.2 |
| 8 | Study Sanctuary | The Library of Everything / classical music for deep work, no lyrics | 767914 | 8500 | 90.3 |
| 9 | Thinking Sanctuary | Alright, Time to Think / Cello & Felt Piano for Deep Concentration | 1736154 | 19700 | 88.1 |
| 10 | Neural Focus Music | Focus Music - Ambient Binaural Beats For Deep Concentration And Studying In A Calm Workspa | 170620 | 1940 | 87.9 |
| 11 | Atmospheric Electronic | DARK CYBERPUNK - Music for Work, Study & Focus | 104835 | 1300 | 80.6 |
| 12 | SoundFlow Lab | NIGHT PROTOCOL / Dark Cyberpunk Music for Deep Work & Focus | 906181 | 11400 | 79.5 |
| 13 | Focus Engine | Deep Work Music - Ambient Study Music And Focus Beats For Peak Daily Flow State | 150469 | 1930 | 78.0 |
| 14 | BrainFlow Beats | Deep Work Music In A Cozy Winter Cabin / Instrumental Work Music For Intense Focus And Pro | 852695 | 11700 | 72.9 |
| 15 | StillMind Studio | Calm Work Office Music And Study Vibes For Deep Focus Beats Plus Concentration Beats Produ | 511913 | 7200 | 71.1 |
| 16 | SoundFlow Lab | DARK SIGNAL / Cyberpunk Music for Deep Work & Focus | 670114 | 11400 | 58.8 |
| 17 | Flow State Lab | Flow State Music For Deep Work / Hyper Focus Music For Coding And Deep Concentration Ambie | 69081 | 1310 | 52.7 |
| 18 | FUGUE — Intelligent Focus Music | EMERGENCE — Lock In ( Focus Music) | 111530 | 2180 | 51.2 |
| 19 | Pure Grit Studio | music that will actually let you focus. | 1051393 | 20900 | 50.3 |
| 20 | Deep Citadel | Deep Work Music For Intense Focus And High Productivity To Finish Your Task Faster Today | 356585 | 8770 | 40.7 |
| 21 | Empyreal Ambient | DUNE Music for Meditation, Rest & Focus / 3 Hours / No Ads | 568436 | 15600 | 36.4 |
| 22 | Deep Citadel | Deep Work Music - Ambient Music For Focus And Productivity At Your Scenic Autumn Desk Work | 285867 | 8770 | 32.6 |
| 23 | Empyreal Ambient | Immersive DUNE Ambience for Work and Deep Focus / 3 Hours / No Ads | 427526 | 15600 | 27.4 |
| 24 | aeonix. | You’re Running Out Of Excuses / Neon Electronic Focus Music | 30074 | 1160 | 25.9 |
| 25 | Productivity FM | music to stay locked in | 975507 | 40300 | 24.2 |
| 26 | ADHD Hyperfocus | ADHD Focus – No Ads / 40Hz Deep Work Music / ADHD Hyperfocus | 152810 | 7870 | 19.4 |
| 27 | Calm Work Studio | Deep Work Music for Extreme Concentration 🎧 Lock In Your Focus / Productivity & Flow State | 121482 | 6540 | 18.6 |
| 28 | Afterhours Acoustics | Soft Acoustic Covers for Work From Home / Calm Office Background Music | 287803 | 16300 | 17.7 |
| 29 | Work & Focus | Deep Work Music / Ambient Focus Music & Flow State Music For Intense Coding And Studying S | 17652 | 994 | 17.7 |
| 30 | Calm Work Studio | Calm Work Music 🎧 Enter the Deep Focus Zone / Extreme Concentration & Productive Flow | 75010 | 6540 | 11.5 |


---

# Part 4. THUMBNAILS: how the prompts are made today

Flow: (1) P3 picks a `thumbnail_family` (the look) per video from the focus template's list; P2 learns which look wins. (2) When the video is rendered, P6 builds three template prompts A/B/C from `styles.json` (`guide.py`): A = P2's look, B and C = two other looks. (3) The 'Claude director' (Claude Sonnet via the Claude Code CLI) rewrites each into a new scene + lettering + phrase (`ART_SYSTEM`, `art_prompt`), checked by code (`art_problem`); the style guide's rules are appended. (4) The owner pastes the three prompts into Nano Banana Pro, uploads A/B/C in the Studio; A is also the still picture of the whole video.

#### `services/media_factory/thumbnail_art/styles.json`

The style guide: looks, prompts, typography, phrases, rules, worlds.

```json
{
  "schema_version": "thumbnail-styles-v1",
  "guide_version": "2026-11-24",
  "evidence": {
    "scan": "data/thumbnail_trends/2026-11-04 (scripts/thumbnail_trend_scan.py)",
    "method": "147 long-form (>= 20 min) videos from 8 focus-music searches published in the last 90 days, ranked by views per channel subscriber (floored at 1,000); top 30 reviewed, at most 2 per channel.",
    "not_used": "Bright clickbait text over brains or faces (#3 MEMORIZE FASTER, #26 ADHD FOCUS) ranked, but they sell brainwave or medical claims this channel does not make.",
    "v2_review": "2026-11-05: the owner's first art from guide 2026-11-04 compared with the top 30. The winners are nearly empty rooms where the window view fills most of the frame, bright golden-hour or clear blue-hour light, no person or one tiny distant figure, and text on open sky; and they spread over clearly different looks (open-view room, neon city, monumental scale, one-object meme, cozy cabin, hands from above). Our art was cluttered (drawings pinned on every wall), dark, showed a man up close with text across him, and A, B and C were three versions of one dark room with the same lettering. v2 makes every scene minimal and bright, keeps people out of the foreground, puts the text on open sky, gives each look its own lettering, and picks A, B and C from three different looks with three different phrases.",
    "v3_review": "2026-11-24: the owner rejected B's hands-from-above prompt (a near-black top-down keyboard flat-lay with typing hands): it vanishes at phone size and in dark mode, puts a person in the foreground and says nothing about the music. B is now an instrument still life (a glowing synth, drum machine or tape deck behind a notebook) on a bright dusty-teal wall, and no style shows hands."
  },
  "rules": [
    "16:9 landscape YouTube thumbnail that still reads clearly at phone size: one clear subject, strong light-dark contrast, bright enough to read when small.",
    "Minimal and uncluttered: no papers, posters, sketches or clutter on the walls or the desk; large calm empty areas.",
    "No other text, letters, numbers, logos or watermarks besides the phrase given.",
    "Every object is plain and unbranded: no brand names, logos or trademarks anywhere.",
    "No real or famous person, no face and no hands; at most one tiny distant figure, never a person in the foreground."
  ],
  "text_policy": "Every phrase in texts is short, names focus or work (the channel is focus music for work, ADR-0044; mood words such as stillness or slow read as sleep or meditation), and makes no claim about brainwaves, Hz, ADHD, memory or health. The styles keep the brand's charcoal, graphite, warm amber and cool white (ADR-0044), except the neon city (saturated cyan and red neon, as the scan's cyberpunk winners #11, #12, #16) and the bright meme style.",
  "styles": {
    "cinematic_workspace_vista": {
      "label": "Open view from a minimal room",
      "look": "open_view",
      "evidence_ranks": [2, 5, 7, 10, 13, 17, 20, 22, 27, 29, 30],
      "prompt": "Photorealistic wide cinematic photograph of a nearly empty, minimal modern room where a floor-to-ceiling window fills about 70 percent of the frame and opens onto {vista}. In the lower third, one simple desk with an open laptop and a small warm lamp, {accent}. Golden-hour or clear blue-hour light, a bright sky, strong warm-against-cool contrast, clean and calm, no people.",
      "typography": "Across the open sky in the upper middle, render the words \"{text}\" in thin, elegant, very widely letter-spaced capital letters in soft white with a faint glow, large enough to read on a phone.",
      "texts": ["DEEP FOCUS", "CALM WORK", "QUIET FOCUS", "MINIMAL FLOW", "FOCUS MUSIC"]
    },
    "electric_city_night": {
      "label": "Neon city at night",
      "look": "neon_city",
      "evidence_ranks": [11, 12, 16, 24],
      "prompt": "Cinematic digital art of a vast rain-wet futuristic city at night seen from high above: glowing towers, a deep black sky, saturated cyan and red-magenta neon reflecting on wet streets, volumetric fog, very high contrast. One small lone silhouette or motorbike in the lower foreground, no face visible.",
      "typography": "Render the words \"{text}\" huge and bold in a heavy condensed sans-serif, stacked across the left half, bright white with a red-magenta neon glow, filling about half the frame width.",
      "texts": ["NIGHT FOCUS", "DEEP WORK", "LATE SHIFT WORK", "SYSTEM FOCUS", "DARK FOCUS"]
    },
    "desk_instrument_still_life": {
      "label": "Instrument still life on a writing desk",
      "look": "instrument_still_life",
      "evidence_ranks": [6, 4, 9],
      "prompt": "Photorealistic still life seen from the side at eye level: a clean light-oak writing desk with an open notebook and a fountain pen resting across the page, and just behind it {object} glow a soft warm amber. A warm desk lamp lights the scene from the left. Behind the desk, a smooth, softly lit dusty-teal wall with plenty of calm empty space. Warm amber against cool teal, gentle shallow depth of field, quiet late-evening mood, bright and clean overall, no people and no hands.",
      "typography": "In the empty upper half, render the words \"{text}\" in large, clean, widely letter-spaced white capital letters with a faint soft shadow, centred.",
      "texts": ["ENTER DEEP FOCUS", "LOCK IN", "HYPERFOCUS", "FLOW STATE"],
      "objects": ["a small plain unbranded vintage analog synthesizer whose keys and knobs", "a compact plain unbranded drum machine whose square pads", "a small plain unbranded cassette tape deck whose level meters"]
    },
    "monumental_minimal": {
      "label": "Monumental scale, one tiny figure",
      "look": "monumental",
      "evidence_ranks": [8, 16, 18, 21, 23],
      "prompt": "Epic minimalist cinematic image of an enormous brutalist structure rising over {vista}, dwarfing a single tiny human figure far away. Dusk light with one warm light source, huge empty negative space, a sense of silence and scale, photorealistic.",
      "typography": "Render the word \"{text}\" in an elegant thin serif with wide letter spacing, centered in the empty sky, in warm off-white.",
      "texts": ["FOCUS", "DEEP FOCUS", "FOCUS MODE", "FLOW STATE"]
    },
    "meme_object_lowercase": {
      "label": "One object, lowercase caption",
      "look": "meme_object",
      "evidence_ranks": [19, 25],
      "prompt": "Clean product-style studio photograph of {object} centered on a plain {background} background, soft natural shadow, lots of empty space, no other objects, crisp and bright like an internet meme image.",
      "typography": "Below the object, render the text \"{text}\" in bold lowercase sans-serif letters ending with a period, in near-black, centered.",
      "texts": ["focus.", "lock in.", "deep work.", "no distractions.", "one more hour."],
      "objects": ["a pair of plain unbranded over-ear headphones", "a single steaming plain white ceramic coffee mug", "a plain unbranded matte black mechanical keyboard", "a simple brass desk lamp switched on", "a closed plain black notebook with a pen on top"]
    },
    "cozy_retreat_desk": {
      "label": "Cozy cabin with a view",
      "look": "cozy_cabin",
      "evidence_ranks": [14],
      "prompt": "Photorealistic cozy photograph of a warm wooden cabin room at dusk: a crackling fireplace, soft blankets on a chair, a glowing laptop on a low wooden desk, and a large window onto a snowy valley with small village lights. Warm amber light inside against cool blue outside, inviting and uncluttered, no people.",
      "typography": "Across the window's sky, render the words \"{text}\" in soft white, widely letter-spaced capitals.",
      "texts": ["WARM FOCUS", "DEEP WORK", "CABIN FOCUS", "FOCUS & WORK"]
    }
  },
  "worlds": {
    "architect_studio_night": {"accent": "with one rolled blueprint beside the laptop", "vista": "a city skyline at blue hour with the last orange light on the horizon"},
    "drafting_table_dawn": {"accent": "with a single sheet of drafting paper and a pencil", "vista": "misty mountains in first golden light"},
    "minimal_desk_monolith": {"accent": "and nothing else on the desk", "vista": "a calm sea under a pale sunrise sky"},
    "observatory_workspace": {"accent": "with a slim telescope by the window", "vista": "a star-filled night sky above snowy peaks"},
    "server_hall_glow": {"accent": "with one small glowing server light in the corner", "vista": "a coastline at blue hour with city lights along the shore"},
    "circuit_grid_abstract": {"accent": "with thin glowing light lines on the floor", "vista": "an abstract landscape of light grids at dusk"},
    "blueprint_hall": {"accent": "with one rolled blueprint beside the laptop", "vista": "a fjord under a soft golden evening sky"},
    "rainy_night_desk": {"accent": "with a mug of tea and raindrops running down the glass", "vista": "a rain-streaked city at night with soft blurred lights"},
    "sunrise_home_office": {"accent": "with a coffee cup and a small green plant", "vista": "quiet rooftops and trees in warm sunrise light"},
    "late_night_library": {"accent": "with a stack of books and a green banker's lamp", "vista": "a moonlit stone courtyard seen past tall wooden bookshelves"},
    "city_apartment_night": {"accent": "with a pair of headphones beside the laptop", "vista": "a city skyline at night with thousands of warm lit windows"},
    "snowy_cabin_desk": {"accent": "with a steaming mug and a wool blanket over the chair", "vista": "a snowy forest valley at dusk with softly falling snow"},
    "train_window_journey": {"accent": "and a paper coffee cup on the small table", "vista": "green hills and a river passing by in soft morning light"}
  },
  "default_world": {"accent": "and nothing else on the desk", "vista": "a calm ocean cliff at sunset"},
  "meme_backgrounds": ["white", "light warm grey", "soft beige"]
}
```

#### `services/media_factory/thumbnail_art/guide.py`

The template prompt builder (A/B/C).

```python
"""The thumbnail style guide and the image prompts written from it (owner decision 2026-11-04).

P6 cannot draw a thumbnail that wins clicks: its own artwork is Pillow shapes. The owner
makes each package's thumbnails in an image model (Nano Banana Pro) from three prompts
P6 writes here. ``styles.json`` holds the styles the 2026-11-04 trend scan found winning
in the focus-music niche, with the scan ranks each one came from, the rules every image
keeps, and one scene per visual world. It is reviewed against each new scan
(``scripts/thumbnail_trend_scan.py``); its ``guide_version`` is recorded on every job.

Variant A uses the style P2 chose for the package (its ``thumbnail_family``), so P2 can
learn from it; B and C use two other styles, each of a different ``look`` from A and
from each other (an open-view room, a neon city, monumental scale, ...), with three
different phrases, so a YouTube "Test & Compare" run tests genuinely different pictures
(guide 2026-11-05: three variants of one dark room taught nothing). Every choice is a
stable hash of the package id: the same package always gets the same prompts.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

__all__ = ["ART_VARIANTS", "DEFAULT_STYLE", "GUIDE_PATH", "ArtPrompt", "StyleGuide",
           "build_prompts", "load_style_guide"]

GUIDE_PATH: Final[Path] = Path(__file__).with_name("styles.json")
ART_VARIANTS: Final[tuple[str, ...]] = ("art_a", "art_b", "art_c")
DEFAULT_STYLE: Final[str] = "cinematic_workspace_vista"
"""Variant A's style when P2 names none or one the guide does not hold: the scan's
most frequent winner (11 of the top 30)."""


@dataclass(frozen=True, slots=True)
class ArtPrompt:
    variant_key: str
    style_id: str
    text: str
    prompt: str


@dataclass(frozen=True, slots=True)
class StyleGuide:
    guide_version: str
    rules: tuple[str, ...]
    styles: dict[str, dict[str, Any]]
    worlds: dict[str, dict[str, str]]
    default_world: dict[str, str]
    meme_backgrounds: tuple[str, ...]


def load_style_guide(path: Path = GUIDE_PATH) -> StyleGuide:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if raw.get("schema_version") != "thumbnail-styles-v1":
        raise ValueError(f"{path}: unknown style guide schema {raw.get('schema_version')!r}")
    styles = raw["styles"]
    if DEFAULT_STYLE not in styles or len(styles) < len(ART_VARIANTS):
        raise ValueError(f"{path}: needs {DEFAULT_STYLE} and at least three styles")
    for style_id, style in styles.items():
        if not style.get("texts") or "{text}" not in style.get("typography", ""):
            raise ValueError(f"{path}: style {style_id} needs texts and a {{text}} typography")
    return StyleGuide(
        guide_version=str(raw["guide_version"]), rules=tuple(raw["rules"]), styles=styles,
        worlds=raw["worlds"], default_world=raw["default_world"],
        meme_backgrounds=tuple(raw["meme_backgrounds"]),
    )


def _pick(options: list[str] | tuple[str, ...], *parts: str) -> str:
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).digest()
    return options[int.from_bytes(digest[:4], "big") % len(options)]


def _look(guide: StyleGuide, style_id: str) -> str:
    return str(guide.styles[style_id].get("look") or style_id)


def build_prompts(guide: StyleGuide, *, package_id: str, thumbnail_family: str | None,
                  visual_world: str) -> list[ArtPrompt]:
    """Three prompts, one per art variant, each a different style."""
    first = thumbnail_family if thumbnail_family in guide.styles else DEFAULT_STYLE
    others = sorted((s for s in guide.styles if s != first),
                    key=lambda s: hashlib.sha256(f"{package_id}|{s}".encode()).hexdigest())
    chosen = [first]
    for style_id in others:  # a different look from every style already chosen
        if len(chosen) < len(ART_VARIANTS) and _look(guide, style_id) not in {
                _look(guide, c) for c in chosen}:
            chosen.append(style_id)
    for style_id in others:  # a guide with too few looks still yields three styles
        if len(chosen) < len(ART_VARIANTS) and style_id not in chosen:
            chosen.append(style_id)
    world = guide.worlds.get(visual_world, guide.default_world)
    rules = " ".join(guide.rules)
    prompts: list[ArtPrompt] = []
    used: set[str] = set()
    for variant_key, style_id in zip(ART_VARIANTS, chosen, strict=False):
        style = guide.styles[style_id]
        fresh = [t for t in style["texts"] if t.casefold() not in used] or style["texts"]
        text = _pick(fresh, package_id, style_id, "text")
        used.add(text.casefold())
        scene = style["prompt"].format(
            accent=world.get("accent", ""), vista=world["vista"],
            object=_pick(style.get("objects") or ["a plain unbranded desk lamp"],
                         package_id, style_id, "object"),
            background=_pick(guide.meme_backgrounds, package_id, "background"))
        prompts.append(ArtPrompt(
            variant_key=variant_key, style_id=style_id, text=text,
            prompt=f"{scene} {style['typography'].format(text=text)} {rules}"))
    return prompts
```

#### `packages/plm_platform/dashboard/director.py (lines 819-878)`

The Claude rewrite: system prompt, schema and user prompt.

```python
ART_SYSTEM: Final = (
    "You are the art director of a YouTube channel of instrumental deep-focus electronic "
    "music for work. For one video you write the three image prompts (A, B, C) the owner "
    "pastes into an image model to make its thumbnails; the one the owner picks is also "
    "the still picture shown for the whole video. Keep each picture's given look (A's "
    "look is the one the channel is testing), but write a new scene for it: setting, "
    "time of day, light, palette, camera angle and main object, fitting this video's "
    "title and songs, clearly different from its template, from the other two pictures "
    "and from the recent videos' pictures. The three are tested against each other, so "
    "they must not share a place: only A is set in the video's visual world; B and C "
    "each take a setting of their own, outside that world and unlike each other (a "
    "train, a city or a cabin in one picture means none in the others). Every scene: a 16:9 thumbnail that reads at "
    "phone size (one clear subject, strong light-dark contrast, bright enough when "
    "small), minimal and uncluttered with large calm empty areas, nothing branded, no "
    "real or famous person, no faces and no hands, at most one tiny distant figure, no "
    "text in the scene. Write the scene as plain description without quotation marks. "
    "The lettering is one sentence on where and how the phrase is lettered (on empty "
    "space, typeface, colour), with the phrase in double quotes exactly once. The phrase "
    "is one to three words, at most 24 characters, letters only, about focus or work; no "
    "claims about brainwaves, Hz, ADHD, memory or health, no sleep, relaxation or "
    "meditation words; the three phrases differ and none repeats a recent video's "
    "phrase. Keep the brand palette (charcoal, graphite, warm amber, cool white) unless "
    "the look is neon or bright by nature. Answer only with the requested JSON.")

ART_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {
        "pictures": {"type": "array", "items": {
            "type": "object",
            "properties": {"letter": {"type": "string"}, "scene": {"type": "string"},
                           "lettering": {"type": "string"}, "phrase": {"type": "string"}},
            "required": ["letter", "scene", "lettering", "phrase"]}},
        "review": {"type": "string"}},
    "required": ["pictures", "review"]}


def art_prompt(brief: ArtBrief) -> str:
    pictures = [{"letter": v.letter, "look": v.label,
                 "setting": ("the video's visual world" if n == 0 else
                             "your own, outside the video's visual world and unlike the "
                             "other pictures' (ignore any view or place its template names)"),
                 "template_prompt": v.prompt, "template_phrase": v.text}
                for n, v in enumerate(brief.variants)]
    return (
        "Write the three pictures of this video.\n\n"
        f"Video: {json.dumps(brief.direction, ensure_ascii=False)}\n\n"
        "Pictures (\"template_prompt\" is what the code wrote from a fixed template, the "
        "same for every video: write a new scene in the same look, and a phrase of your "
        "own, not the template's):\n"
        f"{json.dumps(pictures, ensure_ascii=False, indent=1)}\n\n"
        "The recent videos' pictures, newest first (look different from them, and use "
        "none of their phrases):\n"
        f"{json.dumps(brief.recent, ensure_ascii=False, indent=1)}\n\n"
        "Return pictures: one entry per letter with scene, lettering and phrase; and "
        "review: one or two sentences on how the three differ from each other and from "
        "the recent videos.")


# -- the video brief (plan §2.1) -------------------------------------------------------------
```

#### `packages/plm_platform/dashboard/director.py (lines 591-725)`

The code checks every Claude-written picture must pass.

```python
ART_LIMIT: Final = 1800
"""Characters of one scene and its lettering (the guide's rules are appended)."""
RECENT_ART: Final = 4
_ART_SUFFIXES: Final = (".png", ".jpg", ".jpeg", ".webp")
_PHRASE: Final = re.compile(r"[A-Za-z][A-Za-z '&.!-]*")
_CLAIM: Final = re.compile(
    r"\b(?:hz|hertz|adhd|brain\w*|memor\w*|iq|binaural|heal\w*|cure\w*|sleep\w*|"
    r"meditat\w*|relax\w*|stillness|slow\w*|anxiety|insomnia|dopamine)\b", re.IGNORECASE)
"""Phrase words the guide's text policy rules out (claims; sleep or meditation reads)."""
_BODY: Final = re.compile(r"\b(?:hands?|fingers?|selfies?|portraits?)\b", re.IGNORECASE)
_BODY_NEGATED: Final = re.compile(
    r"\b(?:no|without|never)\s+(?:[a-z-]+\s+){0,2}?(?:hands?|fingers?|selfies?|portraits?)"
    r"(?:\s*(?:,|\bor\b|\band\b)\s*(?:no\s+)?(?:hands?|fingers?|faces?))*\b", re.IGNORECASE)
_QUOTED: Final = re.compile(r"[\"“”]([^\"“”]*)[\"“”]")


@dataclass(frozen=True, slots=True)
class ArtVariant:
    """One of P6's three pictures, as the template wrote it."""

    letter: str
    style_id: str
    label: str
    look: str
    prompt: str
    text: str


@dataclass(frozen=True, slots=True)
class ArtBrief:
    folder: Path
    direction: dict[str, Any]
    variants: list[ArtVariant]
    rules: str
    """The guide's rules, appended to every accepted scene."""
    recent: list[dict[str, Any]]


def _letter(variant: Mapping[str, Any]) -> str:
    return str(variant.get("variant_key") or "").removeprefix("art_").upper()


def art_job_open(folder: Path) -> dict[str, Any] | None:
    """The package's job while Claude may still write it: never written by the director
    and no image saved in its folder yet (the owner is not working from it)."""
    try:
        job = json.loads((folder / "job.json").read_text(encoding="utf-8"))
        saved = any(p.is_file() and p.suffix.lower() in _ART_SUFFIXES for p in folder.iterdir())
    except (OSError, ValueError):
        return None
    if (not isinstance(job, dict) or job.get("written_by") or saved
            or not isinstance(job.get("variants"), list)):
        return None
    return job


def recent_art(inbox: Path, exclude: str, limit: int = RECENT_ART) -> list[dict[str, Any]]:
    """The newest other jobs' pictures (style, phrase, prompt), newest first."""
    jobs: list[tuple[float, dict[str, Any]]] = []
    for path in inbox.glob("mpkg_*/job.json"):
        if path.parent.name == exclude:
            continue
        try:
            jobs.append((path.stat().st_mtime, json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError):
            continue
    out = []
    for _, job in sorted(jobs, key=lambda j: j[0], reverse=True)[:limit]:
        out.append({"title": job.get("title"), "pictures": [
            {"style": v.get("style_id"), "phrase": v.get("text"),
             "prompt": str(v.get("prompt") or "")[:700]}
            for v in job.get("variants") or [] if isinstance(v, dict)]})
    return out


def art_problem(scene: str, lettering: str, phrase: str, *,
                taken: Iterable[str] = ()) -> str | None:
    """Why Claude's picture cannot be used, or ``None``. ``taken``: phrases already used
    (this video's other pictures, the recent videos)."""
    if not _PHRASE.fullmatch(phrase) or len(phrase.split()) > 3 or len(phrase) > 24:
        return f"phrase {phrase!r} is not one to three words of letters (at most 24 characters)"
    if phrase.casefold() in {t.casefold() for t in taken}:
        return f"phrase {phrase!r} repeats a recent picture's phrase"
    if _CLAIM.search(phrase):
        return f"phrase {phrase!r} makes a claim or reads as sleep or meditation"
    if not scene.strip() or not lettering.strip():
        return "the scene or the lettering is empty"
    if len(scene) + len(lettering) > ART_LIMIT:
        return f"scene and lettering are more than {ART_LIMIT} characters"
    if _QUOTED.search(scene) or any(q in scene for q in "\"“”"):
        return "the scene quotes words (only the phrase may be lettered)"
    if [q.strip() for q in _QUOTED.findall(lettering)] != [phrase]:
        return "the lettering does not quote the phrase exactly once (and nothing else)"
    body = _BODY.search(_BODY_NEGATED.sub(" ", scene))
    if body:
        return f"the scene shows a person up close ({body.group(0)!r})"
    if _URL.search(scene) or _URL.search(lettering):
        return "contains a URL"
    return _artist_problem(f"{scene} {lettering}")


def _store_art(brief: ArtBrief, written: Mapping[str, tuple[str, str]],
               refused: Mapping[str, str], director: dict[str, Any]) -> bool:
    """Write the job once (``written``: letter -> prompt, phrase) and its PROMPTS.md;
    ``False`` when an image was saved or the job written in the meantime."""
    job = art_job_open(brief.folder)
    if job is None:
        return False
    md_path = brief.folder / "PROMPTS.md"
    md = md_path.read_text(encoding="utf-8") if md_path.is_file() else None
    for variant in job["variants"]:
        letter = _letter(variant)
        if letter in written:
            prompt, phrase = written[letter]
            if md is not None:
                md = md.replace(
                    f"## {letter}.png: {variant.get('style_id')} (text: \"{variant.get('text')}\")",
                    f"## {letter}.png: {variant.get('style_id')} (text: \"{phrase}\")", 1)
                md = md.replace(str(variant.get("prompt")), prompt, 1)
            variant.update(template_prompt=variant.get("prompt"),
                           template_text=variant.get("text"), prompt=prompt, text=phrase,
                           written_by="claude")
        else:
            variant.update(written_by="template",
                           director_refused=refused.get(letter, director.get("reason")))
    job["written_by"] = "claude" if written else "template"
    job["director"] = director
    _write_atomic(brief.folder / "job.json", json.dumps(job, indent=1, ensure_ascii=False))
    if md is not None:
        _write_atomic(md_path, md)
    return True


# -- the requests ----------------------------------------------------------------------------
```

#### `packages/plm_platform/dashboard/director_packaging.py (lines 448-467)`

What channel memory adds to the thumbnail request.

```python
# -- the thumbnail director's brief (§2.4) --------------------------------------------------


def art_context(studio: Studio, run: Mapping[str, Any], package_id: str) -> dict[str, Any]:
    """What the thumbnail director adds to its brief: channel memory's last thumbnails
    (style, world, title, CTR) and the owner's new-art notes (this video's first)."""
    rows = [r for r in studio._recent_videos()
            if r.uploaded and r.media_package_id != package_id][:studio.windows.world]
    notes = [n for n in studio.notes() if n.get("kind") == "new_art"]
    mine = [str(n.get("note")) for n in notes if n.get("media_package_id") == package_id
            or (run.get("workflow_id") and n.get("workflow_id") == run.get("workflow_id"))]
    others = [str(n.get("note")) for n in notes if str(n.get("note")) not in mine][-5:]
    return {
        "recent_thumbnails": [
            {"title": r.title, "thumbnail_style": r.thumbnail_style,
             "visual_world": r.visual_world,
             "ctr_pct": None if r.results is None or r.results.click_through_rate is None
             else round(r.results.click_through_rate * 100, 2)} for r in rows],
        "owner_new_art_requests_for_this_video": mine,
        "owner_new_art_requests_on_earlier_videos": others}
```

#### Example: the latest generated prompts (as the owner received them)

````markdown
# Thumbnails for: Focus Music for Creative Work & Writing — Downtempo Synth

Package `mpkg_b3888917e9c85be1`, style guide 2026-11-24.

Paste each prompt into Nano Banana Pro (16:9). Save the image you like into this folder under the name shown (PNG, JPEG or WebP, at least 1280 px wide), then run `plm media thumbnail-import mpkg_b3888917e9c85be1`. Image A is also the video's picture, held still for the whole video, so save it at full size (1920 px wide or more).

## A.png: desk_instrument_still_life (text: "DEEP FOCUS")

```
A walnut writing desk stands beside a tall rain-streaked window at night, fine raindrops tracing down the glass while distant streetlights blur into soft warm smears beyond. On the desk, an open notebook lies with a pen resting across the page, and next to it sits a compact, plain unbranded analog synthesizer, a single row of its keys glowing a soft warm amber in the dark. A small desk lamp lights the scene from the left, and the wall behind is a smooth deep charcoal with plenty of calm empty space. Camera at eye level from the side, shallow depth of field, warm amber light against the cool blue-grey glow of the rainy window, quiet late-night mood, no people. In the calm empty charcoal wall above the desk, render the phrase "DEEP FOCUS" in clean, widely letter-spaced white capital letters with a faint soft shadow, centred. 16:9 landscape YouTube thumbnail that still reads clearly at phone size: one clear subject, strong light-dark contrast, bright enough to read when small. Minimal and uncluttered: no papers, posters, sketches or clutter on the walls or the desk; large calm empty areas. No other text, letters, numbers, logos or watermarks besides the phrase given. Every object is plain and unbranded: no brand names, logos or trademarks anywhere. No real or famous person, no face and no hands; at most one tiny distant figure, never a person in the foreground.
```

## B.png: electric_city_night (text: "CITY FOCUS")

```
Cinematic digital art viewed from a quiet rooftop ledge looking straight down into a narrow neon-lit alley far below at night: tall building walls press close on either side, lined with glowing cyan and magenta signs reflected on the wet pavement, thin steam drifting upward between them. A deep black sky fills most of the upper frame, and one tiny distant figure crosses the far end of the alley. Strong high contrast throughout, the dark rooftop ledge in the foreground left mostly empty and uncluttered. Stacked down the right half of the frame in a heavy condensed sans-serif, render "CITY FOCUS" bright white edged with a cyan-magenta neon glow. 16:9 landscape YouTube thumbnail that still reads clearly at phone size: one clear subject, strong light-dark contrast, bright enough to read when small. Minimal and uncluttered: no papers, posters, sketches or clutter on the walls or the desk; large calm empty areas. No other text, letters, numbers, logos or watermarks besides the phrase given. Every object is plain and unbranded: no brand names, logos or trademarks anywhere. No real or famous person, no face and no hands; at most one tiny distant figure, never a person in the foreground.
```

## C.png: meme_object_lowercase (text: "stay focused.")

```
Clean product-style studio photograph of a single plain wooden pencil balanced perfectly upright on its sharpened tip, centred on a plain soft taupe background, a long soft shadow stretching to one side, lots of empty space, no other objects, crisp and bright like an internet meme image. Below the pencil, render the text "stay focused." in bold lowercase sans-serif letters ending with a period, in near-black, centred. 16:9 landscape YouTube thumbnail that still reads clearly at phone size: one clear subject, strong light-dark contrast, bright enough to read when small. Minimal and uncluttered: no papers, posters, sketches or clutter on the walls or the desk; large calm empty areas. No other text, letters, numbers, logos or watermarks besides the phrase given. Every object is plain and unbranded: no brand names, logos or trademarks anywhere. No real or famous person, no face and no hands; at most one tiny distant figure, never a person in the foreground.
```
````


---

# Part 5. MUSIC: how the song style prompts are made today

Flow: (1) P2 picks an arm (sub-style). (2) P3 materialises a package of 7-16 track specs from the sub-style's template and its arrangement palette (`arrangements.py`: lead, groove, texture, mood, tempo, key per song, rotated so songs differ). (3) P4 turns each spec into a prompt (`prompts.py`) and writes a sheet for the owner's tool: Suno Styles text (`suno_styles`) or Flow Music Prompt text. (4) The Claude director rewrites every song's text (`SONGS_SYSTEM`, `songs_prompt`), checked by `styles_problem`; a failing text keeps the template. (5) The owner pastes each text into Suno/Flow Music by hand and uploads the WAVs. P5 rejects songs outside 70-110 BPM or with vocals.

#### The focus sub-style templates (`services/experiments/genome/templates/genome_templates.json`, focus entries)

```json
{
 "focus_electronic_base": {
  "genre": "focus_electronic",
  "subgenre": null,
  "mood": [
   "focused",
   "calm"
  ],
  "use_case": [
   "study_focus",
   "focus"
  ],
  "language": "instrumental",
  "vocal_mode": "instrumental",
  "vocal_gender": "none",
  "energy": "low",
  "bpm": {
   "min_bpm": 76,
   "max_bpm": 96,
   "target_bpm": 86
  },
  "bpm_limits": {
   "min_bpm": 70,
   "max_bpm": 100
  },
  "energy_limits": [
   "low",
   "medium"
  ],
  "mood_limits": [
   "focused",
   "calm",
   "dreamy",
   "hopeful",
   "uplifting"
  ],
  "key_profile": "D_minor",
  "lyric_density": "instrumental",
  "song_structure": "loop_progression",
  "hook_profile": "atmospheric",
  "instrumentation_profile": [
   "muted_synth_pluck",
   "soft_analog_pad",
   "soft_electronic_drums",
   "warm_sub_bass"
  ],
  "production_style": "clean_modern",
  "track_duration": {
   "min_seconds": 150,
   "max_seconds": 270,
   "target_seconds": 210
  },
  "playlist_duration": {
   "min_seconds": 1200,
   "max_seconds": 1800,
   "target_seconds": 1500
  },
  "visual_world": "minimal_desk_monolith",
  "visual_motion_profile": "slow_parallax",
  "thumbnail_family": "cinematic_workspace_vista",
  "title_archetype": "activity_genre",
  "alternatives": {
   "visual_world": [
    "minimal_desk_monolith",
    "rainy_night_desk",
    "sunrise_home_office",
    "late_night_library",
    "city_apartment_night",
    "snowy_cabin_desk",
    "train_window_journey"
   ],
   "visual_motion_profile": [
    "slow_parallax",
    "static_ambient",
    "subtle_loop"
   ],
   "thumbnail_family": [
    "cinematic_workspace_vista",
    "electric_city_night",
    "desk_instrument_still_life",
    "monumental_minimal",
    "meme_object_lowercase",
    "cozy_retreat_desk"
   ],
   "title_archetype": [
    "activity_genre",
    "mood_context",
    "scene_duration"
   ],
   "hook_profile": [
    "atmospheric",
    "instrumental_riff",
    "slow_burn"
   ],
   "song_structure": [
    "loop_progression",
    "ambient_evolving"
   ],
   "production_style": [
    "clean_modern",
    "analog_warm",
    "minimalist"
   ]
  }
 },
 "focus_future_garage": {
  "parent": "focus_electronic_base",
  "subgenre": "future_garage_focus",
  "visual_world": "rainy_night_desk",
  "energy": "low",
  "bpm": {
   "min_bpm": 78,
   "max_bpm": 96,
   "target_bpm": 87
  },
  "key_profile": "F_minor",
  "song_structure": "loop_progression",
  "hook_profile": "atmospheric",
  "instrumentation_profile": [
   "airy_synth_pad",
   "pitched_synth_chops",
   "shuffled_soft_garage_drums",
   "reese_sub_bass"
  ],
  "production_style": "deep_reverb_spacious"
 },
 "focus_soft_cyber_electronica": {
  "parent": "focus_electronic_base",
  "subgenre": "soft_cyber_electronica",
  "visual_world": "city_apartment_night",
  "energy": "medium",
  "bpm": {
   "min_bpm": 82,
   "max_bpm": 96,
   "target_bpm": 91
  },
  "key_profile": "E_minor",
  "song_structure": "loop_progression",
  "hook_profile": "instrumental_riff",
  "instrumentation_profile": [
   "glassy_fm_synth",
   "digital_pad",
   "soft_glitch_percussion",
   "pulsing_sub_bass"
  ],
  "production_style": "crisp_digital"
 },
 "focus_minimal_pulse": {
  "parent": "focus_electronic_base",
  "subgenre": "minimal_pulse",
  "visual_world": "minimal_desk_monolith",
  "energy": "medium",
  "bpm": {
   "min_bpm": 82,
   "max_bpm": 96,
   "target_bpm": 92
  },
  "key_profile": "A_minor",
  "song_structure": "loop_progression",
  "hook_profile": "instrumental_riff",
  "instrumentation_profile": [
   "sequenced_synth_pluck",
   "filtered_pad",
   "muted_kick_pulse",
   "soft_shaker"
  ],
  "production_style": "minimalist"
 },
 "focus_ambient_breakbeat": {
  "parent": "focus_electronic_base",
  "subgenre": "ambient_breakbeat",
  "visual_world": "train_window_journey",
  "energy": "medium",
  "bpm": {
   "min_bpm": 80,
   "max_bpm": 96,
   "target_bpm": 85
  },
  "key_profile": "D_minor",
  "song_structure": "loop_progression",
  "hook_profile": "atmospheric",
  "instrumentation_profile": [
   "echo_electric_guitar",
   "ambient_synth_pad",
   "soft_breakbeat_drums",
   "rolling_sub_bass"
  ],
  "production_style": "warm_spacious"
 },
 "focus_downtempo_synth": {
  "parent": "focus_electronic_base",
  "subgenre": "downtempo_synth",
  "visual_world": "snowy_cabin_desk",
  "energy": "low",
  "bpm": {
   "min_bpm": 74,
   "max_bpm": 96,
   "target_bpm": 84
  },
  "key_profile": "C_minor",
  "song_structure": "loop_progression",
  "hook_profile": "slow_burn",
  "instrumentation_profile": [
   "analog_poly_synth",
   "string_pad",
   "downtempo_drums",
   "round_synth_bass"
  ],
  "production_style": "analog_warm"
 },
 "focus_deep_work_chillstep": {
  "parent": "focus_electronic_base",
  "subgenre": "deep_work_chillstep",
  "visual_world": "late_night_library",
  "energy": "low",
  "bpm": {
   "min_bpm": 70,
   "max_bpm": 84,
   "target_bpm": 74
  },
  "key_profile": "G_minor",
  "song_structure": "loop_progression",
  "hook_profile": "slow_burn",
  "instrumentation_profile": [
   "lush_synth_pad",
   "felt_piano",
   "half_time_soft_drums",
   "smooth_sub_bass"
  ],
  "production_style": "smooth_wide"
 },
 "focus_restrained_retro_future": {
  "parent": "focus_electronic_base",
  "subgenre": "restrained_retro_future",
  "visual_world": "city_apartment_night",
  "energy": "low",
  "bpm": {
   "min_bpm": 80,
   "max_bpm": 96,
   "target_bpm": 86
  },
  "key_profile": "A_minor",
  "song_structure": "loop_progression",
  "hook_profile": "instrumental_riff",
  "instrumentation_profile": [
   "warm_analog_arpeggio",
   "chorus_pad",
   "soft_gated_drums",
   "analog_synth_bass"
  ],
  "production_style": "analog_warm"
 },
 "focus_organic_electronic": {
  "parent": "focus_electronic_base",
  "subgenre": "organic_electronic",
  "visual_world": "sunrise_home_office",
  "energy": "medium",
  "bpm": {
   "min_bpm": 80,
   "max_bpm": 96,
   "target_bpm": 89
  },
  "key_profile": "G_major",
  "song_structure": "loop_progression",
  "hook_profile": "atmospheric",
  "instrumentation_profile": [
   "kalimba",
   "granular_pad",
   "hand_percussion",
   "warm_sub_bass"
  ],
  "production_style": "organic_warm"
 },
 "focus_piano_synth_concentration": {
  "parent": "focus_electronic_base",
  "subgenre": "piano_synth_concentration",
  "visual_world": "rainy_night_desk",
  "energy": "low",
  "bpm": {
   "min_bpm": 70,
   "max_bpm": 88,
   "target_bpm": 78
  },
  "key_profile": "Eb_major",
  "song_structure": "ambient_evolving",
  "hook_profile": "slow_burn",
  "instrumentation_profile": [
   "felt_piano",
   "soft_synth_pad",
   "minimal_electronic_drums",
   "warm_sub_bass"
  ],
  "production_style": "intimate_clean"
 }
}
```

#### `services/experiments/materialization/arrangements.py`

Per-song arrangement palettes and rotation (the musical variety).

```python
"""Versioned, deterministic album-level contrast directions for P3 track briefs.

Contrast changes *arrangement*, never the treatment's genre, BPM, vocal mode or duration.
These directions make the plan audibly more varied only if the provider follows them;
listening/embedding QA remains necessary.

* **Lead.** The foreground lead is always a melodic instrument. Textures and drums
  (vinyl crackle, a kick) stay in the palette but are never named as the lead.
* **Genre palette (v4, owner 2026-10-31).** The 2026-10-23 content audit traced the
  sameness of the first albums to one sonic universe on every track (warm tape texture,
  Rhodes, rain, a riff over a chord loop) and asked for an album-level style budget and
  time-varying energy. A genre listed in :data:`_GENRE_PALETTES` therefore varies, per
  track and in rotation, the key, lead, bass, drums, colour instrument, production,
  hook, structure and energy. Only the album texture (the genome's non-melodic,
  non-drum instruments, e.g. vinyl crackle) stays on every track. A dimension the
  experiment is testing (``held``) is never varied, so a treatment stays clean.
  A genre without a palette keeps its genome's values.
* **Focus electronic (v6, ADR-0044 amendment 2026-11-01).** The brand's genre gets a
  palette with no vinyl crackle, trap kit or neon texture, energies no higher than
  ``medium`` and only subdued grooves. A sub-style in :data:`_SUBGENRE_PALETTES`
  replaces the genre palette's lead, bass, drums and colour with its own, so the nine
  sub-styles keep their own sound while the album still rotates; the direction records
  the ``subgenre`` so top-up tracks rebuild from the same palette.
* **Focus electronic is background music (v7, owner 2026-11-03).** The first Flow Music
  songs had a melody, bass and kick that stood out, which pulls attention from the work.
  A focus track names no riff or catchy hook and no forward bass (reese, rolling,
  pulsing, octave), takes its melody from :data:`_FOCUS_MELODIES` instead of the shared
  patterns, and carries :data:`FOCUS_MIX` (``mix_balance``) and :data:`FOCUS_AVOID`
  (``avoid``, which P4 adds to the negative prompt).
* **Each focus song has its own character (v9, owner 2026-11-27).** The real sheets all
  opened with the same seven terms and one mood per video. A focus track now carries a
  ``track_mood`` (from :data:`FOCUS_MOODS`, every other track the video's own mood, the
  rest the other moods in a per-video order), an ``energy_shape``, a ``texture`` (the
  sub-style's own atmosphere phrases) and a ``scene``; ``album_moods`` keeps the video's
  moods so a top-up rebuilds the same order. No two tracks of one package share a
  (lead, texture, energy shape) combination. Each sub-style has wider lead, bass, drum,
  pad, production and texture sets of its own, so videos of different sub-styles (P3
  picks a fresh one per video) share no texture. P4 opens the prompt with this character.
* **Across videos (v10, variety plan 2026-11-28 §1.4).** Two videos of one sub-style could
  share song characters, since each was seeded on its own. A package now also avoids the
  (lead, texture, energy shape) combinations of the sub-style's recent videos (channel
  memory, ``avoid``), still deterministic given that history; when every pair of a lead
  is taken, only the package's own rule applies.
* **Background, not a song (v11, owner 2026-12-04).** A focus track's harmony and
  arrangement arc come from focus-only sets (no melody-first opening, no lead entry or
  lift), and a busy groove becomes a calm one, as for an ambient track.
"""
from __future__ import annotations

import hashlib
from collections.abc import Collection, Sequence
from typing import Any, Final

ARRANGEMENT_VERSION: Final[str] = "p3-album-contrast-v11"
_PATTERNS: Final[tuple[tuple[str, str, str, str], ...]] = (
    ("syncopated offbeat accents", "short ascending question phrases", "sparse sustained voicings", "minimal opening, gradual layers"),
    ("straight laid-back pulse", "long descending legato lines", "moving inner voices", "melody-first opening, sparse ending"),
    ("half-time with silent gaps", "call-and-response fragments", "pedal harmony with subtle color changes", "delayed lead entry, late lift"),
    ("gentle swung subdivisions", "repeating three-note cell with variation", "alternating chord inversions", "full opening, reduced middle section"),
    ("broken rhythm with unexpected rests", "stepwise wandering motif", "slow harmonic rhythm", "textural introduction, focused finale"),
    ("steady spacious groove", "leaps separated by long pauses", "higher-register color voicings", "intimate opening, expanding second half"),
    ("percussive interlocking rhythm", "rhythmic motif more than melody", "lower-register countermotion", "instrumental break midway"),
    ("restrained pulse with brief fills", "answering melody in a contrasting register", "open intervals and delayed resolutions", "gradual thinning toward the ending"),
)


FOCUS_MIX: Final[str] = (
    "background listening, the melody sits back behind the pads, soft muted kick, warm "
    "round bass low in the mix, nothing that grabs attention, dynamic master with "
    "headroom, peaks well below full scale")
FOCUS_AVOID: Final[str] = (
    "catchy hook, prominent lead melody, punchy kick, booming or distorted bass, sudden "
    "loud accents, clipping, brickwall limiting, loud over-compressed master")
_FOCUS_MELODIES: Final[tuple[str, ...]] = (
    "sparse understated motif", "slow long tones with long rests",
    "soft repeating figure that never climaxes", "gentle stepwise phrases, low in the mix",
    "few notes over sustained chords", "quiet fragments that fade into the pads",
)
"""Melodic motion for focus tracks: present but never the thing the listener notices."""
_FOCUS_HARMONIES: Final[tuple[str, ...]] = (
    "sparse sustained voicings", "pedal harmony with subtle color changes",
    "slow harmonic rhythm", "open intervals and delayed resolutions",
    "two chords gently alternating", "long held pad chords",
)
"""Harmonic motion for focus tracks (v11): slow and static, nothing that pulls ahead."""
_FOCUS_ARCS: Final[tuple[str, ...]] = (
    "pads and texture first, motif enters softly later", "minimal opening, gradual layers",
    "textural introduction, steady middle, quiet ending", "even level throughout, no lift",
    "gradual thinning toward the ending", "slow fade in, slow fade out",
)
"""Arrangement arcs for focus tracks (v11). The general patterns' "melody-first opening",
"delayed lead entry, late lift" and "instrumental break midway" put a melody or an event
in front of the listener (owner, 2026-12-04: a focus track sounded like a song)."""

FOCUS_MOODS: Final[tuple[str, ...]] = ("focused", "calm", "dreamy", "hopeful", "uplifting")
"""The focus identity's moods (ADR-0044; the templates' ``mood_limits``)."""
_ENERGY_SHAPES: Final[tuple[str, ...]] = (
    "slow gentle build", "steady even flow", "gentle swell and fade",
    "soft rise then settle", "slow breathing dynamics", "gradual unfolding layers",
)
"""How a focus track's energy moves: always gentle, never a drop or a big lift."""
_SCENES: Final[tuple[str, ...]] = (
    "late night desk glow", "early morning light", "quiet library hours",
    "city lights at dusk", "snow outside the window", "night train window",
    "open sky calm", "soft sunrise haze", "warm lamp light", "rooftop at blue hour",
)
"""A scene phrase per focus track: an everyday place or time to work in."""

_NON_MELODIC: Final[tuple[str, ...]] = (
    "crackle", "hiss", "noise", "rain", "ambience", "field_recording", "room_tone",
    "texture", "kick", "snare", "hat", "drum", "perc", "808", "clap", "rimshot",
)
"""Name fragments of instruments that cannot carry a melody (never the lead)."""

_DRUMS: Final[tuple[str, ...]] = (
    "kick", "snare", "hat", "drum", "perc", "808", "clap", "rimshot")

_GENRE_PALETTES: Final[dict[str, dict[str, tuple[str, ...]]]] = {
    # No rain and no Rhodes-on-every-track: those were the first albums' shared sound.
    "lofi": {
        "lead": ("dusty_rhodes", "felt_piano", "nylon_guitar", "clean_jazz_guitar",
                 "vibraphone", "muted_trumpet"),
        "bass": ("upright_bass", "warm_sub_bass", "muted_electric_bass"),
        # "" is a track without drums (an interlude)
        "drums": ("sidechain_kick", "dusty_boom_bap_drums", "brushed_drums",
                  "soft_rimshot_kit", ""),
        "color": ("soft_analog_pad", "warm_string_pad", "tape_hiss", "glockenspiel",
                  "cafe_room_tone", "music_box"),
        "key_profile": ("F_major", "D_minor", "Bb_major", "G_minor", "Eb_major", "C_minor",
                        "A_minor", "C_major"),
        "production_style": ("tape_saturated", "lofi_textured", "analog_warm"),
        "hook_profile": ("instrumental_riff", "atmospheric", "slow_burn"),
        "song_structure": ("loop_progression", "ambient_evolving", "loop_progression"),
        "energy": ("low", "medium", "low"),
    },
    # Values for production, hook and structure come from each genre's template
    # alternatives; instruments and keys are the genre's common vocabulary.
    "ambient": {
        "lead": ("felt_piano", "bowed_cello", "ambient_electric_guitar_swells", "soft_flute",
                 "celesta", "glass_harmonica"),
        "bass": ("sub_drone", "bowed_double_bass", "low_analog_drone"),
        "drums": ("", "", "distant_frame_drum", ""),
        "color": ("shimmer_pad", "choir_pad", "wind_chimes", "tape_loop", "string_drone",
                  "water_ambience"),
        "key_profile": ("D_major", "A_minor", "F_major", "E_minor", "C_major", "G_major",
                        "B_minor", "Eb_major"),
        "production_style": ("cinematic", "minimalist"),
        "hook_profile": ("atmospheric", "slow_burn", "atmospheric"),
        "song_structure": ("ambient_evolving",),
        "energy": ("very_low", "low", "very_low"),
    },
    "synthwave": {
        "lead": ("analog_poly_synth", "saw_lead_synth", "fm_electric_piano", "synth_brass",
                 "chorused_electric_guitar", "arpeggiated_pluck_synth"),
        "bass": ("arpeggiated_synth_bass", "octave_synth_bass", "fretless_electric_bass"),
        "drums": ("gated_reverb_drums", "linn_drum_machine", "electronic_tom_kit", "",
                  "808_kit"),
        "color": ("lush_string_pad", "choir_pad", "tape_hiss", "neon_city_ambience",
                  "bell_synth", "noise_sweep"),
        "key_profile": ("A_minor", "E_minor", "D_minor", "F#_minor", "C_minor", "G_minor",
                        "Bb_major", "F_major"),
        "production_style": ("analog_warm", "clean_modern", "tape_saturated"),
        "hook_profile": ("instrumental_riff", "slow_burn", "atmospheric"),
        "song_structure": ("loop_progression", "intro_verse_chorus", "ambient_evolving"),
        "energy": ("medium", "low", "high"),
    },
    "jazz": {
        "lead": ("jazz_piano", "tenor_saxophone", "muted_trumpet", "vibraphone",
                 "hollow_body_guitar", "flugelhorn"),
        "bass": ("upright_bass", "walking_upright_bass", "fretless_electric_bass"),
        "drums": ("brushed_drums", "ride_cymbal_kit", "soft_rimshot_kit", ""),
        "color": ("hammond_organ", "string_section", "rhodes_comping", "flute_doubling",
                  "cafe_room_tone", "vinyl_crackle"),
        "key_profile": ("Bb_major", "F_major", "Eb_major", "C_minor", "D_minor", "G_minor",
                        "Ab_major", "C_major"),
        "production_style": ("clean_modern", "analog_warm"),
        "hook_profile": ("instrumental_hook", "slow_burn", "atmospheric"),
        "song_structure": ("head_solos_head", "ballad_aaba", "head_solos_head"),
        "energy": ("low", "medium", "low"),
    },
    "city_pop": {
        "lead": ("electric_piano", "synth_brass", "clean_funk_guitar", "alto_saxophone",
                 "fm_electric_piano", "glossy_poly_synth"),
        "bass": ("slap_bass", "fingerstyle_electric_bass", "synth_bass"),
        "drums": ("tight_funk_kit", "linn_drum_machine", "disco_kit", "live_pop_kit"),
        "color": ("string_section", "horn_section", "glossy_pad", "congas", "chorus_guitar",
                  "bell_synth"),
        "key_profile": ("Eb_major", "F_major", "Ab_major", "Bb_major", "D_major", "E_major",
                        "C_major", "G_major"),
        "production_style": ("analog_warm", "clean_modern"),
        "hook_profile": ("immediate", "first_chorus", "slow_burn"),
        "song_structure": ("verse_chorus_bridge", "intro_verse_chorus", "hook_forward"),
        "energy": ("medium", "high", "medium", "low"),
    },
    "rnb": {
        "lead": ("rhodes", "reverb_guitar", "wurlitzer", "nylon_guitar", "felt_piano",
                 "synth_pluck"),
        "bass": ("808_bass", "warm_sub_bass", "fingerstyle_electric_bass"),
        "drums": ("trap_hat_808_kit", "laid_back_live_kit", "snap_and_rim_kit",
                  "boom_bap_drums"),
        "color": ("string_pad", "vocal_chop_texture", "airy_synth_pad", "finger_snaps",
                  "vinyl_crackle", "choir_pad"),
        "key_profile": ("C_minor", "Eb_major", "F_minor", "Bb_minor", "Ab_major", "G_minor",
                        "Db_major", "D_minor"),
        "production_style": ("warm_analog", "clean_modern", "cinematic"),
        "hook_profile": ("vocal_refrain", "slow_burn", "first_chorus", "immediate"),
        "song_structure": ("verse_chorus_bridge", "intro_verse_chorus", "hook_forward"),
        "energy": ("medium", "low", "medium"),
    },
    "house": {
        "lead": ("warm_synth_stabs", "piano_chords", "rhodes", "plucked_synth",
                 "vocal_chop_lead", "organ_stabs"),
        "bass": ("deep_bass", "rolling_sub_bass", "acid_bassline"),
        # house keeps its four-on-the-floor kick on every track
        "drums": ("four_on_floor_kick", "four_on_floor_kick_with_shuffled_hats",
                  "four_on_floor_kick_with_congas", "minimal_four_on_floor_kick"),
        "color": ("lush_pad", "string_stabs", "filtered_noise_riser", "shaker_percussion",
                  "dub_chords", "choir_pad"),
        "key_profile": ("A_minor", "F_minor", "D_minor", "G_minor", "C_minor", "E_minor",
                        "Bb_minor", "F#_minor"),
        "production_style": ("clean_modern", "analog_warm"),
        "hook_profile": ("immediate", "slow_burn", "first_chorus"),
        "song_structure": ("build_drop_breakdown", "extended_groove", "build_drop_breakdown"),
        "energy": ("high", "medium", "high"),
        "groove": ("steady four-on-the-floor pulse", "shuffled offbeat hats",
                   "rolling percussive groove", "stripped-back kick and clap",
                   "syncopated bass-led groove"),
    },
    # ADR-0044: deep-focus electronic; steady, subdued, never a drop or a high-energy lift.
    "focus_electronic": {
        "lead": ("muted_synth_pluck", "felt_piano", "glassy_fm_synth", "soft_analog_lead",
                 "echo_electric_guitar", "marimba_synth"),
        "bass": ("warm_sub_bass", "round_synth_bass", "soft_round_sub_bass"),
        "drums": ("soft_electronic_drums", "shuffled_soft_garage_drums",
                  "soft_breakbeat_drums", "minimal_electronic_drums", ""),
        "color": ("soft_analog_pad", "granular_pad", "filtered_pad", "digital_pad",
                  "chorus_pad", "airy_synth_pad"),
        "key_profile": ("D_minor", "A_minor", "F_major", "E_minor", "C_major", "G_minor",
                        "Bb_major", "B_minor"),
        "production_style": ("clean_modern", "analog_warm", "minimalist"),
        "hook_profile": ("atmospheric", "slow_burn", "atmospheric"),
        "song_structure": ("loop_progression", "ambient_evolving", "loop_progression"),
        "energy": ("low", "medium", "low"),
        "groove": ("steady spacious groove", "straight laid-back pulse",
                   "half-time with silent gaps", "restrained pulse with brief fills",
                   "soft shuffled pulse"),
        "texture": ("soft studio air", "warm analog hum", "gentle shimmer",
                    "quiet desk ambience", "slow reverb tails", "faint tape hiss",
                    "calm room tone"),
    },
}
"""Per-genre values each track rotates through (v4: lofi; v5: all seven template genres;
v6: focus_electronic)."""

_SUBGENRE_PALETTES: Final[dict[str, dict[str, tuple[str, ...]]]] = {
    "future_garage_focus": {
        "lead": ("pitched_synth_chops", "airy_synth_lead", "felt_piano", "muted_synth_pluck",
                 "echo_electric_guitar", "soft_bell_synth", "warm_synth_keys",
                 "soft_detuned_synth"),
        "bass": ("soft_round_sub_bass", "warm_sub_bass", "filtered_sub_bass", "deep_sine_bass"),
        "drums": ("shuffled_soft_garage_drums", "swung_soft_garage_drums",
                  "sparse_garage_percussion", "soft_two_step_drums", ""),
        "color": ("airy_synth_pad", "granular_pad", "tape_delay_wash", "soft_string_pad",
                  "filtered_pad", "distant_room_tone", "foggy_chord_pad"),
        "production_style": ("deep_reverb_spacious", "hazy_wide", "dark_spacious",
                             "muted_warm"),
        "texture": ("night rain hush", "distant city hum", "soft tape hiss",
                    "foggy reverb tails", "muffled street ambience", "wet pavement shimmer",
                    "late night air"),
    },
    "soft_cyber_electronica": {
        "lead": ("glassy_fm_synth", "digital_bell_lead", "soft_arp_synth", "crystal_pluck_synth",
                 "muted_synth_pluck", "fm_electric_piano", "soft_square_lead",
                 "glass_mallet_synth"),
        "bass": ("filtered_sub_bass", "round_synth_bass", "warm_sub_bass", "soft_fm_bass"),
        "drums": ("soft_glitch_percussion", "minimal_electronic_drums", "soft_electronic_drums",
                  "clicky_micro_beats", ""),
        "color": ("digital_pad", "granular_pad", "shimmer_pad", "soft_noise_bed",
                  "bitcrushed_texture", "glass_pad", "data_stream_pad"),
        "production_style": ("crisp_digital", "clean_modern", "glossy_minimal", "precise_wide"),
        "texture": ("soft data hum", "tiny digital clicks", "glassy shimmer", "server room air",
                    "fine bitcrushed sparkle", "cool screen glow", "gentle glitch dust"),
    },
    "minimal_pulse": {
        "lead": ("sequenced_synth_pluck", "muted_synth_pluck", "marimba_synth", "soft_bell_synth",
                 "felt_piano", "filtered_arp_synth", "soft_mallet_synth", "sine_pluck"),
        "bass": ("filtered_sub_bass", "warm_sub_bass", "round_synth_bass", "soft_sine_bass"),
        "drums": ("muted_kick_pulse", "minimal_electronic_drums", "soft_shaker_perc",
                  "soft_rimshot_pulse", "soft_clicks_and_kick"),
        "color": ("filtered_pad", "soft_analog_pad", "dub_chord_echo", "tape_hiss",
                  "granular_pad", "digital_pad", "thin_string_pad"),
        "production_style": ("minimalist", "clean_modern", "dry_precise", "analog_warm"),
        "texture": ("steady ticking clock", "soft metronomic clicks", "quiet room tone",
                    "faint dub echo", "dry analog hum", "subtle filter movement",
                    "pencil on paper"),
    },
    "ambient_breakbeat": {
        "lead": ("echo_electric_guitar", "felt_piano", "soft_analog_lead",
                 "ambient_electric_guitar_swells", "muted_synth_pluck", "vibraphone",
                 "soft_rhodes", "glassy_guitar_harmonics"),
        "bass": ("soft_round_sub_bass", "warm_sub_bass", "round_synth_bass",
                 "muted_electric_bass"),
        "drums": ("soft_breakbeat_drums", "brushed_breakbeat_drums", "filtered_breakbeat_drums",
                  "lazy_soft_breaks", ""),
        "color": ("ambient_synth_pad", "shimmer_pad", "granular_pad", "soft_string_pad",
                  "tape_delay_wash", "airy_synth_pad", "slow_chorus_pad"),
        "production_style": ("warm_spacious", "analog_warm", "dusty_wide", "clean_modern"),
        "texture": ("passing train rumble", "wind through open windows", "distant traffic wash",
                    "soft tape flutter", "warm air movement", "faraway station echoes",
                    "gentle motion blur"),
    },
    "downtempo_synth": {
        "lead": ("analog_poly_synth", "fm_electric_piano", "soft_analog_lead", "felt_piano",
                 "chorused_electric_guitar", "muted_synth_pluck", "warm_brass_synth",
                 "soft_saw_lead"),
        "bass": ("round_synth_bass", "fretless_electric_bass", "warm_sub_bass",
                 "soft_analog_bass"),
        "drums": ("downtempo_drums", "soft_electronic_drums", "brushed_drums", "lazy_soft_beat",
                  ""),
        "color": ("string_pad", "soft_analog_pad", "chorus_pad", "tape_hiss", "granular_pad",
                  "warm_string_pad", "slow_sweep_pad"),
        "production_style": ("analog_warm", "tape_warm", "soft_saturated", "smooth_wide"),
        "texture": ("fireplace warmth", "soft wind outside", "warm tape saturation",
                    "wooden cabin room tone", "slow analog drift", "frosted window hush",
                    "low amber glow"),
    },
    "deep_work_chillstep": {
        "lead": ("felt_piano", "lush_synth_lead", "soft_bell_synth",
                 "ambient_electric_guitar_swells", "airy_synth_lead", "celesta",
                 "soft_pluck_synth", "warm_glass_keys"),
        "bass": ("smooth_sub_bass", "warm_sub_bass", "round_synth_bass", "deep_sine_bass"),
        "drums": ("half_time_soft_drums", "half_time_brushed_drums", "minimal_electronic_drums",
                  "sparse_half_time_kit", ""),
        "color": ("lush_synth_pad", "shimmer_pad", "soft_string_pad", "granular_pad",
                  "airy_synth_pad", "glass_pad", "wide_reverb_pad"),
        "production_style": ("smooth_wide", "deep_reverb_spacious", "polished_cinematic",
                             "soft_wide"),
        "texture": ("page turns in a quiet hall", "deep reverb haze", "soft library air",
                    "distant thunder roll", "slow sub swells", "dim lamp hum",
                    "high ceiling echoes"),
    },
    "restrained_retro_future": {
        "lead": ("warm_analog_arpeggio", "analog_poly_synth", "fm_electric_piano",
                 "soft_analog_lead", "chorused_electric_guitar", "arpeggiated_pluck_synth",
                 "vintage_string_synth", "glowing_poly_keys"),
        "bass": ("soft_analog_bass", "soft_synth_bass", "round_synth_bass", "warm_sub_bass"),
        "drums": ("soft_gated_drums", "soft_electronic_drums", "linn_drum_machine",
                  "soft_drum_machine", ""),
        "color": ("chorus_pad", "lush_string_pad", "tape_hiss", "bell_synth", "soft_analog_pad",
                  "slow_filter_sweep_pad", "vintage_string_pad"),
        "production_style": ("analog_warm", "retro_tape", "soft_chorused", "clean_modern"),
        "texture": ("warm cassette hiss", "crt monitor hum", "night highway glow",
                    "soft chorus shimmer", "old computer room air", "faded vhs warmth",
                    "distant skyline hum"),
    },
    "organic_electronic": {
        "lead": ("kalimba", "marimba", "nylon_guitar", "soft_flute", "handpan", "felt_piano",
                 "wooden_mallet_synth", "acoustic_guitar_harmonics"),
        "bass": ("warm_sub_bass", "upright_bass", "round_synth_bass", "soft_acoustic_bass"),
        "drums": ("hand_percussion", "soft_frame_drum_kit", "shaker_and_rim_perc",
                  "brushed_wood_perc", ""),
        "color": ("granular_pad", "wooden_click_texture", "soft_string_pad", "airy_synth_pad",
                  "glass_pad", "soft_analog_pad", "warm_reed_pad"),
        "production_style": ("organic_warm", "natural_airy", "earthy_clean", "warm_spacious"),
        "texture": ("morning birdsong far away", "leaves in a soft breeze", "wooden room warmth",
                    "flowing stream hush", "sunlit dust in the air", "soft footsteps on wood",
                    "garden morning air"),
    },
    "piano_synth_concentration": {
        "lead": ("felt_piano", "upright_piano", "soft_synth_lead", "celesta",
                 "felt_piano_with_delay", "music_box_synth", "soft_grand_piano",
                 "warm_electric_piano"),
        "bass": ("warm_sub_bass", "soft_synth_bass", "bowed_double_bass", "soft_cello_drone"),
        "drums": ("minimal_electronic_drums", "", "soft_brushed_kit", "", "gentle_kick_pulse"),
        "color": ("soft_synth_pad", "soft_string_pad", "tape_hiss", "granular_pad",
                  "shimmer_pad", "felt_piano_resonance", "slow_string_swells"),
        "production_style": ("intimate_clean", "close_warm", "soft_room", "clean_modern"),
        "texture": ("piano hammer softness", "quiet room close up", "rain against the window",
                    "soft pedal resonance", "gentle tape warmth", "midnight lamp glow",
                    "cool night air"),
    },
}
"""Sub-style sets (v6, ADR-0044 decision 1; v9 wider, with production and texture): each
replaces its genre palette's lead, bass, drums, colour, production and texture; the genre
palette's other dimensions still rotate."""

# (step, lag) per dimension: a different stride and a per-cycle shift each, so no two
# dimensions move in lockstep and a lead never always meets the same bass or key.
_ROTATION: Final[dict[str, tuple[int, int]]] = {
    "lead": (1, 0), "bass": (2, 6), "drums": (3, 6), "color": (1, 3),
    "key_profile": (5, 0), "production_style": (1, 5), "hook_profile": (2, 5),
    "song_structure": (2, 7), "energy": (1, 7), "groove": (2, 3), "melody": (1, 4),
    "texture": (3, 0), "energy_shape": (1, 5), "scene": (3, 0),
}

STYLE_DIMENSIONS: Final[tuple[str, ...]] = (
    "key_profile", "production_style", "hook_profile", "song_structure", "energy")
"""Genome dimensions a palette varies; the builder applies them to the track."""


_BUSY_GROOVES: Final[frozenset[str]] = frozenset({
    "syncopated offbeat accents", "percussive interlocking rhythm",
    "broken rhythm with unexpected rests", "gentle swung subdivisions"})
_CALM_GROOVES: Final[tuple[str, ...]] = (
    "steady spacious groove", "half-time with silent gaps", "straight laid-back pulse")
_LIFTED: Final[frozenset[str]] = frozenset({"medium", "high", "very_high"})
"""Energies a calm track is brought down from; very_low stays very_low."""

_SOFT_DRUMS: Final[dict[str, str]] = {
    "sidechain_kick": "brushed_drums", "dusty_boom_bap_drums": "soft_rimshot_kit",
    "gated_reverb_drums": "soft_electronic_drums", "linn_drum_machine": "soft_electronic_drums",
    "electronic_tom_kit": "soft_electronic_drums", "808_kit": "soft_electronic_drums"}


def is_melodic(instrument: str) -> bool:
    return not any(fragment in instrument.lower() for fragment in _NON_MELODIC)


def _is_drum(instrument: str) -> bool:
    return any(fragment in instrument.lower() for fragment in _DRUMS)


def _index(dimension: str, turn: int, size: int) -> int:
    step, lag = _ROTATION[dimension]
    return (step * turn + (turn // lag if lag else 0)) % size


def _pick(values: tuple[str, ...], dimension: str, turn: int) -> str:
    return values[_index(dimension, turn, len(values))]


def _focus_character(palette: dict[str, tuple[str, ...]], offset: int, position: int,
                     avoid: Collection[tuple[str, str, str]] = frozenset()) -> tuple[str, str]:
    """The (texture, energy shape) of the track at ``position``: its rotation's values,
    moved on to the next pair whose (lead, texture, energy shape) no earlier track of the
    package has and, when one is left, none in ``avoid`` (the recent videos' songs, v10)."""
    textures, shapes = palette["texture"], _ENERGY_SHAPES
    used: set[tuple[str, str, str]] = set()
    pair = ("", "")
    for earlier in range(position + 1):
        turn = earlier + offset
        lead = _pick(palette["lead"], "lead", turn)
        first_texture = _index("texture", turn, len(textures))
        first_shape = _index("energy_shape", turn, len(shapes))
        pairs = [(textures[(first_texture + bump // len(shapes)) % len(textures)],
                  shapes[(first_shape + bump) % len(shapes)])
                 for bump in range(len(textures) * len(shapes))]
        pair = next((p for p in pairs if (lead, *p) not in used and (lead, *p) not in avoid),
                    None) or next((p for p in pairs if (lead, *p) not in used), pairs[-1])
        used.add((lead, *pair))
    return pair


def _focus_mood(package_id: str, position: int, moods: Sequence[str]) -> str:
    """Every other track takes the video's own mood; the others take the remaining focus
    moods in an order seeded by the package, so a video is not one mood throughout."""
    primary = next((mood for mood in moods if mood in FOCUS_MOODS), FOCUS_MOODS[0])
    if position % 2 == 0:
        return primary
    others = sorted((mood for mood in FOCUS_MOODS if mood != primary),
                    key=lambda mood: hashlib.sha256(f"{package_id}|mood|{mood}".encode()).digest())
    return others[(position // 2) % len(others)]


def arrangement_direction(
    package_id: str, position: int, instrumentation: Sequence[str],
    *, genre: str | None = None, subgenre: str | None = None, held: Collection[str] = (),
    moods: Sequence[str] = (), avoid: Collection[tuple[str, str, str]] = (),
) -> dict[str, Any]:
    """Return reproducible, index-distinct track instructions from declared instruments.

    With a ``genre`` palette the result also carries the track's ``instrumentation``,
    its ``album_instruments`` (to rebuild extensions from) and every
    :data:`STYLE_DIMENSIONS` value not in ``held``, for the builder to apply. A
    ``subgenre`` in :data:`_SUBGENRE_PALETTES` swaps in its instruments and is recorded.
    A focus track also gets its own character (v9): ``track_mood`` (from ``moods``, the
    video's), ``energy_shape``, ``texture`` and ``scene``, with ``album_moods``.
    ``avoid`` are (lead, texture, energy shape) combinations a focus track does not take
    while another pair is left (v10: the songs of the sub-style's recent videos).
    """
    if position < 0:
        raise ValueError("track position must be nonnegative")
    offset = int.from_bytes(hashlib.sha256(package_id.encode("utf-8")).digest()[:2], "big")
    # V1 repeated the entire four-part arrangement every eight tracks. Rotate
    # the independent axes across each eight-track cycle, so the rhythm/melody
    # pair stays unique for 64 successive positions without changing genre,
    # target BPM, duration, key or the experiment's treatment dimensions.
    size = len(_PATTERNS)
    cycle, slot = divmod(position + offset, size)
    rhythm = _PATTERNS[slot][0]
    melody = _PATTERNS[(slot + cycle) % size][1]
    harmony = _PATTERNS[(slot + 3 * cycle) % size][2]
    arc = _PATTERNS[(slot + 5 * cycle) % size][3]
    turn = position + offset
    instruments = [item.strip() for item in instrumentation if item.strip()]
    direction: dict[str, Any] = {
        "policy_version": ARRANGEMENT_VERSION,
        "rhythmic_feel": rhythm,
        "melodic_motion": melody,
        "harmonic_motion": harmony,
        "arrangement_arc": arc,
    }
    palette = _GENRE_PALETTES.get((genre or "").lower())
    if palette is None:
        melodic = [item for item in instruments if is_melodic(item)]
        direction["lead_instrument"] = melodic[turn % len(melodic)] if melodic else ""
        return direction
    if subgenre in _SUBGENRE_PALETTES:
        palette = {**palette, **_SUBGENRE_PALETTES[subgenre]}
        direction["subgenre"] = subgenre
    if "groove" in palette:  # a genre whose feel the generic grooves would contradict
        direction["rhythmic_feel"] = _pick(palette["groove"], "groove", turn)
    if (genre or "").lower() == "focus_electronic":  # background music (v7)
        direction["melodic_motion"] = _pick(_FOCUS_MELODIES, "melody", turn)
        direction["harmonic_motion"] = _pick(_FOCUS_HARMONIES, "melody", turn + 2)
        direction["arrangement_arc"] = _pick(_FOCUS_ARCS, "melody", turn + 3)
        if "groove" not in palette and direction["rhythmic_feel"] in _BUSY_GROOVES:
            direction["rhythmic_feel"] = _CALM_GROOVES[turn % len(_CALM_GROOVES)]
        direction["mix_balance"] = FOCUS_MIX
        direction["avoid"] = FOCUS_AVOID
        # each song its own character (v9)
        direction["album_moods"] = list(moods)
        direction["track_mood"] = _focus_mood(package_id, position, moods)
        direction["texture"], direction["energy_shape"] = _focus_character(
            palette, offset, position, frozenset(avoid))
        direction["scene"] = _pick(_SCENES, "scene", turn)
    lead = _pick(palette["lead"], "lead", turn)
    drums = _pick(palette["drums"], "drums", turn)
    ambient = ("song_structure" not in held
               and _pick(palette["song_structure"], "song_structure", turn) == "ambient_evolving")
    if ambient:  # a drift gets a soft kit or none, and a calm groove, never a busy one
        drums = _SOFT_DRUMS.get(drums, drums)
        if direction["rhythmic_feel"] in _BUSY_GROOVES:
            direction["rhythmic_feel"] = _CALM_GROOVES[turn % len(_CALM_GROOVES)]
    texture = [item for item in instruments if not is_melodic(item) and not _is_drum(item)]
    chosen = [lead, _pick(palette["bass"], "bass", turn), drums,
              _pick(palette["color"], "color", turn), *texture]
    direction["lead_instrument"] = lead
    direction["instrumentation"] = list(dict.fromkeys(item for item in chosen if item))
    direction["album_instruments"] = instruments
    for dimension in STYLE_DIMENSIONS:
        if dimension not in held:
            direction[dimension] = _pick(palette[dimension], dimension, turn)
    if not drums:
        direction["rhythmic_feel"] = "no drums, free-time interlude"
    # A drift or an interlude is calm: lifts in energy go to looped tracks with drums.
    calm = not drums or direction.get("song_structure") == "ambient_evolving"
    if calm and direction.get("energy") in _LIFTED and "energy" not in held:
        direction["energy"] = "low"
    return direction
```

#### `services/music_factory/generation/prompts.py`

Spec -> generation prompt.

```python
"""Structured canonical prompt builder and provenance hashing (PHASE-P4 §6).

Before a prompt exists it is screened against the protected-artist policy shared with
P5 (``plm_platform/policy/protected_artists.json``, R4). A prompt or style tag that names
a protected artist, or asks for a voice clone or impersonation, is refused with
:class:`ProtectedArtistPromptRefused` carrying the reason code: no prompt is returned, so
nothing can be sent to a provider.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from plm_platform.protected_artists import (
    ProtectedArtistPolicy,
    ScreeningHit,
    load_protected_artist_policy,
)

if TYPE_CHECKING:
    from ..ingestion.p3_adapter import AdaptedTrackSpec

__all__ = [
    "CompiledPrompt",
    "ProtectedArtistPromptRefused",
    "build_generation_prompt",
    "compute_prompt_hash",
]


class ProtectedArtistPromptRefused(ValueError):
    """The prompt names a protected artist or requests impersonation (P29, R4).

    ``reason_codes`` are the shared policy's codes (``PROTECTED_ARTIST_REFERENCE_DETECTED``
    and/or ``AI_POLICY_CONFLICT``); ``hits`` name what matched; ``policy_version`` is the
    policy that refused it.
    """

    def __init__(
        self, reason_codes: tuple[str, ...], hits: tuple[ScreeningHit, ...], policy_version: str
    ) -> None:
        terms = ", ".join(f"{h.reason_code}:{h.term_id}" for h in hits)
        super().__init__(f"prompt refused before generation ({terms}) [{policy_version}]")
        self.reason_codes = reason_codes
        self.hits = hits
        self.policy_version = policy_version


@dataclass(frozen=True, slots=True)
class CompiledPrompt:
    """Complete assembled prompt package ready for an AI music provider."""

    prompt: str
    style_tags: tuple[str, ...]
    negative_prompt: str
    prompt_hash: str
    effective_bpm: int
    effective_genre: str


def compute_prompt_hash(
    prompt: str,
    style_tags: tuple[str, ...],
    negative_prompt: str,
) -> str:
    """Calculate deterministic SHA256 hash representing exact prompt provenance."""
    canonical = {
        "prompt": prompt.strip(),
        "style_tags": sorted(style_tags),
        "negative_prompt": negative_prompt.strip(),
    }
    encoded = json.dumps(canonical, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


_CHARACTER_ORDER: tuple[str, ...] = (
    "mood", "energy shape", "texture", "scene", "foreground lead", "instrument palette",
    "production approach", "groove", "melodic character", "harmonic motion",
    "arrangement progression", "hook character", "section structure", "harmonic key", "bpm",
    "energy", "genre", "for", "vocals", "vocal character", "mix balance",
)
"""The descriptor order of a track with its own character (P3 v9, owner 2026-11-27):
Suno weights the opening words most, so the song's mood, energy shape, texture, scene and
lead come first and the genre, purpose and "no vocals" (the same on every song) later. The
lead follows the texture and scene (owner 2026-12-04): a lead named first became the song."""


def _open_with_character(
    descriptors: list[str], direction: dict[str, Any], genre: str
) -> list[str]:
    """``descriptors`` reordered by :data:`_CHARACTER_ORDER`, with the track's energy
    shape, texture and scene added, the lead named once (not again in the palette) and
    the genre as words with its sub-style. A descriptor not listed keeps its place at the
    end (a variant's instruction)."""
    lead = direction.get("lead_instrument")
    subgenre = direction.get("subgenre")
    style = genre.replace("_", " ").lower()
    if isinstance(subgenre, str) and subgenre:
        sub = subgenre.removesuffix("_focus").replace("_", " ")
        style = f"{sub} {style}"
    slots: dict[str, str] = {
        label: f"{label}: {direction[key]}"
        for label, key in (("energy shape", "energy_shape"), ("texture", "texture"),
                           ("scene", "scene"))
        if isinstance(direction.get(key), str) and direction[key].strip()
    }
    rest: list[str] = []
    for text in descriptors:
        label, sep, value = text.partition(": ")
        if text.endswith(" BPM"):
            slots["bpm"] = text
        elif text.endswith(" track") and " " not in text[:-6]:
            slots["genre"] = style
        elif text.startswith("for "):
            slots["for"] = text
        elif text == "instrumental, no vocals" or (not sep and text.endswith(" vocal")):
            slots["vocals"] = text
        elif sep and label == "instrument palette":
            others = [item for item in value.split(", ") if item != lead]
            if others:
                slots[label] = f"{label}: {', '.join(others)}"
        elif sep and label in _CHARACTER_ORDER:
            slots[label] = text
        else:
            rest.append(text)
    return [slots[label] for label in _CHARACTER_ORDER if label in slots] + rest


def build_generation_prompt(
    track_spec: AdaptedTrackSpec,
    *,
    variant_delta: dict[str, Any] | None = None,
    protected_artists: ProtectedArtistPolicy | None = None,
) -> CompiledPrompt:
    """Build a deterministic generation prompt from an adapted C3 track spec.

    Raises :class:`ProtectedArtistPromptRefused` when the prompt or a style tag matches
    the protected-artist policy (the shipped one unless ``protected_artists`` is given).
    """
    delta = variant_delta or {}

    # 1. Core attributes, all from the parsed C3 spec (no fallbacks).
    genre = track_spec.genre
    bpm = track_spec.bpm
    moods = list(track_spec.moods)
    use_cases = list(track_spec.use_cases)
    vocal_mode = track_spec.vocal_mode
    language = track_spec.language

    # 2. Apply variant overrides if present
    if "bpm_offset" in delta:
        bpm += delta["bpm_offset"]
    if "additional_moods" in delta:
        moods.extend(delta["additional_moods"])
    if "override_genre" in delta:
        genre = delta["override_genre"]

    # 3. Assemble descriptive prompt
    descriptors: list[str] = [f"{genre.upper()} track"]
    if moods:
        descriptors.append(f"mood: {', '.join(moods)}")
    if use_cases:
        descriptors.append(f"for {', '.join(use_cases)}")
    descriptors.append(f"{bpm} BPM")

    if vocal_mode == "instrumental":
        descriptors.append("instrumental, no vocals")
    else:
        descriptors.append(f"{language} {vocal_mode}")
        vocal_spec = track_spec.raw_spec.get("vocal_spec", {})
        if isinstance(vocal_spec, dict):
            gender = vocal_spec.get("vocal_gender")
            if isinstance(gender, str) and gender.strip() and gender != "none":
                descriptors.append(f"vocal character: {gender}")

    if track_spec.key_profile:
        descriptors.append(f"harmonic key: {track_spec.key_profile}")
    production_style = track_spec.raw_spec.get("production_style")
    if isinstance(production_style, str) and production_style.strip():
        descriptors.append(f"production approach: {production_style}")

    instrumentation = track_spec.raw_spec.get("instrumentation_spec", {})
    if isinstance(instrumentation, dict):
        instruments = instrumentation.get("instrumentation_profile", [])
        if isinstance(instruments, list) and instruments:
            descriptors.append("instrument palette: " + ", ".join(str(x) for x in instruments))
        hook = instrumentation.get("hook_profile")
        if isinstance(hook, str) and hook.strip():
            descriptors.append(f"hook character: {hook}")

    lyrics = track_spec.raw_spec.get("lyric_spec", {})
    if isinstance(lyrics, dict):
        structure = lyrics.get("song_structure")
        if isinstance(structure, str) and structure.strip():
            descriptors.append(f"section structure: {structure}")
        if vocal_mode != "instrumental":
            density = lyrics.get("lyric_density")
            if isinstance(density, str) and density.strip():
                descriptors.append(f"lyric density: {density}")

    avoid = None
    latitude = track_spec.raw_spec.get("creative_latitude", {})
    if isinstance(latitude, dict):
        energy = latitude.get("energy")
        if isinstance(energy, str) and energy.strip():
            descriptors.append(f"energy: {energy}")
        direction = latitude.get("track_arrangement", {})
        if isinstance(direction, dict):
            for key, label in (
                ("lead_instrument", "foreground lead"),
                ("rhythmic_feel", "groove"),
                ("melodic_motion", "melodic character"),
                ("harmonic_motion", "harmonic motion"),
                ("arrangement_arc", "arrangement progression"),
                ("mix_balance", "mix balance"),
            ):
                value = direction.get(key)
                if isinstance(value, str) and value.strip():
                    descriptors.append(f"{label}: {value}")
            avoid = direction.get("avoid")

    if "extra_instruction" in delta:
        descriptors.append(delta["extra_instruction"])
    if isinstance(latitude, dict) and isinstance(latitude.get("track_arrangement"), dict):
        direction = latitude["track_arrangement"]
        if isinstance(direction.get("energy_shape"), str):  # P3 v9: the song's character
            descriptors = _open_with_character(descriptors, direction, genre)

    full_prompt = ". ".join(descriptors) + "."

    # 4. Style tags
    style_tags_list = [genre.lower(), f"{bpm}bpm"]
    for m in moods:
        style_tags_list.append(m.lower().replace(" ", "_"))
    if vocal_mode == "instrumental":
        style_tags_list.append("instrumental")
    else:
        style_tags_list.append(language.lower())

    if "additional_tags" in delta:
        style_tags_list.extend(delta["additional_tags"])

    # 5. Negative prompt
    negative_prompt = (
        "low quality, distorted audio, noise, harsh frequencies, sudden cutoffs, out of tune"
    )
    # P3's arrangement may name more to avoid (focus music: anything that stands out).
    if isinstance(avoid, str) and avoid.strip():
        negative_prompt = f"{negative_prompt}, {avoid.strip()}"

    style_tuple = tuple(dict.fromkeys(style_tags_list))

    # 6. Refuse before anything can reach a provider (shared policy with P5).
    policy = protected_artists or load_protected_artist_policy()
    screening = policy.screen(full_prompt, *style_tuple)
    if screening.blocked:
        raise ProtectedArtistPromptRefused(
            screening.reason_codes, screening.hits, screening.policy_version
        )

    prompt_hash = compute_prompt_hash(full_prompt, style_tuple, negative_prompt)

    return CompiledPrompt(
        prompt=full_prompt,
        style_tags=style_tuple,
        negative_prompt=negative_prompt,
        prompt_hash=prompt_hash,
        effective_bpm=bpm,
        effective_genre=genre,
    )
```

#### `services/music_factory/providers/suno_manual.py (lines 150-274)`

Prompt -> Suno Styles text and Exclude text.

```python
_STYLE_ORDER: Final = (
    # prompt label -> how the value reads in Suno's Styles box ({} is the value), in the
    # order the Styles text names them after the genre
    ("mood", "{} mood"),
    ("texture", "{}"),
    ("production approach", "{} production"),
    ("instrument palette", "{}"),
    ("foreground lead", "soft {} in the background"),
    ("groove", "{}"),
    ("melodic character", "{}"),
    ("energy", "{} energy"),
    ("vocal character", "{} vocals"),
    ("lyric density", "{} lyric density"),
)
_STYLE_LABELS: Final = frozenset(label for label, _ in _STYLE_ORDER)
_LEFT_OUT: Final = frozenset({"energy shape", "scene", "harmonic motion",
                              "arrangement progression", "hook character",
                              "section structure"})
"""Prompt labels the Styles text leaves out: they say what the song looks like or how it
unfolds, not how it sounds, and Suno follows a short text better than a long one."""
_MIX_WORDS: Final = re.compile(r"\b(?:mix|master\w*|headroom|peaks?|compress\w*|limit\w*|"
                               r"clipping|sits?|full scale)\b", re.IGNORECASE)
"""Mixing and mastering words: Suno does not follow them, so they are left out."""
_EXCLUDE_LEFT_OUT: Final = frozenset({
    "low quality", "distorted audio", "noise", "harsh frequencies", "sudden cutoffs",
    "out of tune", "singing", "choir", "rap", "lyrics", "voice"})
"""Exclude items left out: generic ones Suno gains nothing from, "noise" (it fights the
hiss and hum textures the Styles text asks for) and the vocal words after "vocals"."""
EXCLUDE_MAX: Final = 6
"""Items an Exclude text keeps: Suno weighs a few exclusions, not a long list."""


def _plain_instruction(sentence: str) -> str | None:
    """A variant's arrangement instruction (P4's planner) as plain style phrases, or
    ``None`` when ``sentence`` is not one. The planner's wording is written for a model
    ("within the declared ..., without replacing the supplied ..."); the owner pastes
    style words, and the constraints it repeats are already in the other phrases."""
    if sentence.startswith("Within the declared"):
        return "space between phrases, short phrases with rests and light accents"
    if sentence.startswith("Develop the declared"):
        lead = re.search(r"contrast around (.+?);", sentence)
        who = lead.group(1).replace("_", " ") if lead else "the parts"
        return (f"{who} moving between foreground and background, "
                "phrase density and dynamics changing across sections")
    if sentence.startswith("For independent interpretation"):
        return "its own placement of phrases and rests"
    return None


def suno_styles(request: GenerationRequest) -> str:
    """P4's prompt as a short text for Suno's Styles box (owner 2026-12-14).

    Suno weighs the first words most and follows a short text better than a long one, so
    the genre (and the purpose, unless the genre already says focus) opens; then the mood,
    texture, production, instruments, the lead named after them as soft and in the
    background, groove, melodic character and energy; then tempo, key and "instrumental,
    no vocals"; then the plain-sound parts of the mix balance and a variant's instruction
    as plain style phrases. What a song looks like or how it unfolds (scene, energy shape,
    harmony, arrangement, hook, structure) and mixing words are left out. ``snake_case``
    values become words.
    """
    values: dict[str, str] = {}
    genre = purpose = bpm = key = vocals = None
    mix: list[str] = []
    extra: list[str] = []
    for sentence in (s.strip().rstrip(".").strip() for s in request.prompt.split(". ")):
        if not sentence:
            continue
        label, sep, value = sentence.partition(": ")
        label = label.lower()
        words = value.replace("_", " ")
        plain = _plain_instruction(sentence)
        if plain is not None:
            extra.append(plain)
        elif sep and label in _STYLE_LABELS:
            values[label] = words
        elif sep and label == "harmonic key":
            key = f"key of {words}"
        elif sep and label == "mix balance":
            mix = words.split(", ")
        elif sep and label in _LEFT_OUT:
            continue
        elif sentence.endswith(" BPM"):
            bpm = sentence
        elif sentence.lower().endswith(" track") and " " not in sentence[:-6]:
            genre = sentence[:-6].lower()  # "LOFI track" -> "lofi"
        elif sentence.startswith("for "):
            purpose = sentence.replace("_", " ") + " music"
        elif sentence == "instrumental, no vocals" or (not sep and sentence.endswith(" vocal")):
            vocals = sentence
        elif not sep and genre is None:
            genre = sentence.replace("_", " ")  # P3 v9 names the genre in words
        else:
            extra.append(sentence.replace("_", " "))
    lead = values.get("foreground lead")
    if lead and "instrument palette" in values:  # the lead is named once, as the lead
        others = [item for item in values["instrument palette"].split(", ") if item != lead]
        values["instrument palette"] = ", ".join(others)
    if genre and purpose and "focus" in genre.lower():
        purpose = None  # the genre already says what the music is for
    if lead and lead.startswith("soft "):
        values["foreground lead"] = lead.removeprefix("soft ")  # not "soft soft ..."
    body = [template.format(values[label]) for label, template in _STYLE_ORDER
            if values.get(label)]
    phrases = [genre, purpose, *body, bpm, key, vocals, *mix, *extra]
    parts = [part for phrase in phrases if phrase for part in phrase.split(", ")
             if not _MIX_WORDS.search(part)]  # "low in the mix" inside a phrase too
    return ", ".join(dict.fromkeys(parts))


def suno_exclude(request: GenerationRequest) -> str:
    """P4's negative prompt as a short text for Suno's Exclude box (owner 2026-12-14):
    "vocals" first (always, for an instrumental), without generic items, mixing words or
    anything that fights the Styles text, at most :data:`EXCLUDE_MAX` items."""
    items = [item.strip() for item in request.negative_prompt.split(",") if item.strip()]
    if request.vocal_mode == "instrumental":
        items.insert(0, "vocals")
    kept = [item for item in items
            if item.lower() not in _EXCLUDE_LEFT_OUT and not _MIX_WORDS.search(item)]
    kept = sorted(dict.fromkeys(kept), key=lambda item: item.lower() != "vocals")
    return ", ".join(kept[:EXCLUDE_MAX])


# -- reading a saved WAV -------------------------------------------------------------
```

#### `services/music_factory/providers/flow_music_manual.py`

Flow Music sheet wording.

```python
"""Songs the owner makes in Google Flow Music (Lyria 3.5), imported from an inbox (D10).

Owner decision 2026-10-31: Suno's 20 downloads a month cannot supply one 23-song album,
so the owner makes the songs by hand in Flow Music instead (Google AI Pro includes Flow
Music's Plus plan: about 2,000 songs a month and "Commercial use rights"). Flow Music
has no API, and PLM does not drive the site; it works exactly like
:mod:`.suno_manual` (prompt sheet, all-or-nothing inbox, guarded ``music.import``), with
its own identity, terms and sheet wording.

* **Identity.** Provider ``lyria`` (P3's allowlist applies), model
  :data:`MANUAL_MODEL_ID`; the owner declares the model version (``lyria-3.5``).
* **Rights.** The owner declares the plan (``PLM_FLOW_MUSIC_PLAN_TIER``) and account
  (``PLM_FLOW_MUSIC_ACCOUNT_REF``). Only ``google_ai_pro`` yields terms: Google's AI Pro
  benefits page lists Flow Music's Plus plan with "Commercial use rights", and Google's
  Terms of Service say Google won't claim ownership of generated content. Flow Music's
  own terms page was not found (read 2026-10-31), so until the owner records where and
  when they read Flow Music's terms (``PLM_FLOW_MUSIC_TERMS_REF``) the declaration is
  ``expired_or_unverified``: P5 holds each song as ``COMMERCIAL_LICENSE_UNCERTAIN``.
  Other plans stay commercially unknown.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from plm_contracts import CommercialUseEligibility
from plm_contracts.seams.c4 import ProviderLicenseTerms

from ..domain.models import GenerationRequest
from .suno_manual import (
    SunoManualAdapter,
    SunoManualSettings,
    load_manual_settings,
    suno_exclude,
    suno_styles,
)

__all__ = ["MANUAL_MODEL_ID", "FlowMusicManualAdapter", "load_flow_music_manual_settings"]

MANUAL_MODEL_ID = "flow-music-web-manual"
"""The model id of a song the owner made in Flow Music's web interface."""

INBOX_VAR = "PLM_FLOW_MUSIC_MANUAL_INBOX"
PLAN_TIER_VAR = "PLM_FLOW_MUSIC_PLAN_TIER"
ACCOUNT_REF_VAR = "PLM_FLOW_MUSIC_ACCOUNT_REF"
MODEL_VERSION_VAR = "PLM_FLOW_MUSIC_MODEL_VERSION"
TERMS_REF_VAR = "PLM_FLOW_MUSIC_TERMS_REF"


def load_flow_music_manual_settings(
    env: Mapping[str, str] | None = None,
    dotenv_path: str | Path | None = None,
) -> SunoManualSettings:
    """Read the ``PLM_FLOW_MUSIC_*`` declarations (env, then ``.env``)."""
    return load_manual_settings(
        (INBOX_VAR, PLAN_TIER_VAR, ACCOUNT_REF_VAR, MODEL_VERSION_VAR), env, dotenv_path,
        terms_var=TERMS_REF_VAR)


class FlowMusicManualAdapter(SunoManualAdapter):
    """Imports owner-made Flow Music songs from the inbox (no call to Google)."""

    paid_tiers = frozenset({"google_ai_pro"})
    # basis fits rights_snapshots.basis (128), terms_version its terms_version (64).
    terms_version = "Google ToS 2026-07-30; Google AI Pro benefits read 2026-10-31"
    license_reference = ("https://support.google.com/googleone/answer/14534406 "
                         "(Google AI Pro: Flow Music Plus plan, Commercial use rights)")
    basis = ("owner-declared Google AI Pro plan (Flow Music Plus commercial use); "
             "owner made and downloaded the song in Flow Music")
    inbox_var = INBOX_VAR
    model_version_var = MODEL_VERSION_VAR

    def __init__(self, settings: SunoManualSettings, *, model_id: str = MANUAL_MODEL_ID) -> None:
        super().__init__(settings, model_id=model_id)

    @property
    def provider_id(self) -> str:
        return "lyria"

    def license_terms(self) -> ProviderLicenseTerms | None:
        """The declared plan's terms; unverified until Flow Music's own terms are recorded."""
        terms = super().license_terms()
        recorded = self._settings.terms_ref
        if terms is None:
            return None
        if recorded is None:
            return terms.model_copy(update={
                "commercial_use_status": CommercialUseEligibility.EXPIRED_OR_UNVERIFIED})
        return terms.model_copy(update={"terms_version": f"Flow Music terms: {recorded}"[:64]})

    def _sheet_header(self, track_spec_id: str) -> list[str]:
        model = self._settings.model_version or f"(not declared: set {self.model_version_var})"
        return [
            f"PLM songs to make in Google Flow Music for track {track_spec_id}",
            f"Instrument: {model}. Start a new session, paste the Prompt text into the",
            "prompt box and send it. If Flow Music makes more than one song, pick the",
            "better one, download it as WAV and save it in this folder under the name given.",
        ]

    def _prompt_lines(self, request: GenerationRequest) -> list[str]:
        opening = ("Instrumental only, no vocals" if request.vocal_mode == "instrumental"
                   else "With vocals")
        text = f"{opening}, about {request.duration_seconds} seconds long. {suno_styles(request)}."
        if exclude := suno_exclude(request):
            text += f" Avoid: {exclude}."
        return [f"Prompt ({len(text)} characters; paste all of it):", text]
```

#### `packages/plm_platform/dashboard/director.py (lines 726-818)`

The Claude rewrite of song texts, and the Start brief: system prompts and user prompts.

```python
SONGS_SYSTEM: Final = (
    "You are the music director of a YouTube channel of instrumental deep-focus "
    "electronic music. For each song of one video you write the text the owner pastes "
    "into an AI music tool (Suno's Styles box, or Flow Music's Prompt box), and you review "
    "variety. Rules for every text: keep every fixed fact exactly (tempo in BPM, key, "
    "length, instrumental); include the words \"instrumental\" and \"no vocals\"; never "
    "mention singing, lyrics, voices, choirs or rap except to say there are none; moods "
    "only from: focused, calm, dreamy, hopeful, uplifting; no artist names, no \"in the "
    "style of\" or \"like <artist>\", no URLs; at most 1000 characters on one line of "
    "comma-separated style phrases. Make the songs of this video clearly distinct from "
    "each other (lead instrument, groove, texture, arrangement) while staying inside the "
    "video's sub-style, and clearly different from the recent videos' prompts. This is "
    "background music to work to, not a song: no part may grab attention. The tool weighs "
    "the first words most and follows a short text better than a long one, so write "
    f"{PHRASES_MAX} comma-separated phrases at most, in plain words about how the music "
    "sounds: open with the genre and \"focus music\" (do not start two songs with the "
    "same words after them), then the mood, the background bed (pads, texture), the other "
    "instruments, the lead instrument named once, after the bed, as soft and in the "
    "background, the groove, then BPM, key and \"instrumental, no vocals\". No scene or "
    "story words, and no mixing or mastering words (mix, master, headroom, peaks, "
    "compression, levels): the tool ignores them. Never open with the lead instrument, a "
    "melody, an arpeggio or a riff; never ask for a melody-first opening, a catchy or "
    "prominent melody, a hook or a lift. Name a mood only as one of the allowed words "
    "followed by \"mood\" (never \"study mood\"). Exclude: at most "
    f"{EXCLUDE_MAX} short items, \"vocals\" first, nothing generic (\"low quality\") and "
    "nothing the Styles text asks for (no \"noise\" when it asks for hiss or hum). Answer "
    "only with the requested JSON.")

BRIEF_SYSTEM: Final = (
    "You advise the owner of a YouTube channel of instrumental deep-focus electronic "
    "music for work on the brief of the next video. Pick exactly one sub-style from the "
    "list given and, where offered, one visual world, one thumbnail style and one motion "
    "profile from their lists, so the next video is clearly different from the last ones "
    "and leans towards what viewers responded to (compare each video's results with the "
    "channel's own median, not with other channels). Judge a sub-style by its entry in "
    "style_scores (ratio: its first-week watch minutes against the channel's median, "
    "already discounted for few videos), never by one video's click-through rate: "
    "a video with under 1,000 impressions proves nothing, and a high rate on few "
    "impressions is chance. Write a one-sentence concept of the "
    "video (at most 128 characters): a scene and a working moment, plain words, no artist "
    "or brand names, no URLs, nothing about sleep, relaxation, meditation, brainwaves, Hz "
    "or health, no vocals. Say in one or two sentences what to do differently from the "
    "last videos, and give a one-line reason (at most 160 characters) for the pick. "
    "Answer only with the requested JSON.")

SONGS_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {
        "songs": {"type": "array", "items": {
            "type": "object",
            "properties": {"stem": {"type": "string"}, "styles": {"type": "string"},
                           "exclude": {"type": "string"}},
            "required": ["stem", "styles"]}},
        "review": {"type": "string"}},
    "required": ["songs", "review"]}


def songs_prompt(brief: Brief) -> str:
    songs = [{"stem": s.stem, "box": s.field,
              "fixed": {"bpm": s.facts.bpm, "key": s.facts.key, "moods": list(s.facts.moods),
                        "length_seconds": s.facts.seconds, "instrumental": s.facts.instrumental},
              "template_text": s.text,
              **({"template_exclude": s.exclude} if s.exclude else {})} for s in brief.songs]
    return (
        "Write the text for every song of this video.\n\n"
        f"Video: {json.dumps(brief.direction, ensure_ascii=False)}\n\n"
        "Songs (\"template_text\" is what the code wrote; write your own; \"box\" is where "
        "it is pasted; Flow Music has no Exclude box, so put nothing there for a Prompt):\n"
        f"{json.dumps(songs, ensure_ascii=False, indent=1)}\n\n"
        "The last videos' prompts, newest first (sound different from them):\n"
        f"{json.dumps(brief.recent, ensure_ascii=False, indent=1)}\n\n"
        f"{_song_context(brief.context)}"
        "Return songs: one entry per stem with styles (the full text for its box) and, for "
        "a Styles box only, exclude (what to keep out); and review: one to three sentences "
        "on how the songs differ from each other and from the last videos.")


_SONG_CONTEXT: Final = (
    ("video_brief", "The video's brief (what this video is about; let the songs fit it)"),
    ("sound_findings", ("What the measurements found about the last videos' sound (move "
                       "away from what they share)")),
    ("owner_notes", ("The owner's notes from the Studio, newest first (take them into "
                    "account)")),
    ("rules_of_thumb", ("Rules of thumb from the owner's listening labels (what makes two "
                       "songs sound alike or different to the owner's ears)")))


def _song_context(context: Mapping[str, Any]) -> str:
    """The optional parts of the song request (plan §2.2), each only when it has content."""
    return "".join(f"{label}:\n{json.dumps(context[key], ensure_ascii=False, indent=1)}\n\n"
                   for key, label in _SONG_CONTEXT if context.get(key))
```

#### `packages/plm_platform/dashboard/director.py (lines 754-770)`

The video brief at Start (sub-style, world, thumbnail look, concept).

```python
BRIEF_SYSTEM: Final = (
    "You advise the owner of a YouTube channel of instrumental deep-focus electronic "
    "music for work on the brief of the next video. Pick exactly one sub-style from the "
    "list given and, where offered, one visual world, one thumbnail style and one motion "
    "profile from their lists, so the next video is clearly different from the last ones "
    "and leans towards what viewers responded to (compare each video's results with the "
    "channel's own median, not with other channels). Judge a sub-style by its entry in "
    "style_scores (ratio: its first-week watch minutes against the channel's median, "
    "already discounted for few videos), never by one video's click-through rate: "
    "a video with under 1,000 impressions proves nothing, and a high rate on few "
    "impressions is chance. Write a one-sentence concept of the "
    "video (at most 128 characters): a scene and a working moment, plain words, no artist "
    "or brand names, no URLs, nothing about sleep, relaxation, meditation, brainwaves, Hz "
    "or health, no vocals. Say in one or two sentences what to do differently from the "
    "last videos, and give a one-line reason (at most 160 characters) for the pick. "
    "Answer only with the requested JSON.")
```

#### `packages/plm_platform/dashboard/director.py (lines 256-410)`

The code checks every Claude-written song text must pass.

```python
_VOCAL: Final = (r"vocals?|vocalists?|singers?|singing|sung|lyrics?|rap|rapping|rappers?|"
                 r"choirs?|choral|chants?|chanting|a\s?cappella|acapella|spoken\s+word")
_VOCAL_LIST: Final = (rf"(?:{_VOCAL})(?:\s*(?:/|\bor\b|\band\b|\bnor\b)\s*(?:{_VOCAL})"
                      rf"|\s*,\s*no\s+(?:{_VOCAL}))*")
"""``vocals or lyrics``, ``vocals, no choir``: a comma needs its own ``no``."""
_VOCAL_NEGATED: Final = re.compile(
    rf"\b(?:no|without|free\s+of|zero|never)\s+(?:[a-z-]+\s+){{0,2}}?{_VOCAL_LIST}\b"
    rf"|\b(?:{_VOCAL})[-\s]free\b", re.IGNORECASE)
_VOCAL_WORD: Final = re.compile(rf"\b(?:{_VOCAL})\b", re.IGNORECASE)
_NO_VOCALS: Final = re.compile(r"\b(?:no|without)\s+vocals?\b|\bvocal[-\s]free\b",
                               re.IGNORECASE)
_INSTRUMENTAL: Final = re.compile(r"\binstrumental\b", re.IGNORECASE)
_OFF_MOODS: Final = ("dark", "sad", "melancholic", "melancholy", "gloomy", "somber",
                     "sombre", "aggressive", "angry", "tense", "ominous", "sinister", "eerie",
                     "haunting", "epic", "euphoric", "frantic", "anxious", "depressing",
                     "scary", "romantic", "sensual", "nostalgic", "mysterious", "moody")
_OFF_MOOD: Final = re.compile(rf"\b({'|'.join(_OFF_MOODS)})\b", re.IGNORECASE)
_NEGATED_WORD: Final = re.compile(r"\b(?:no|not|without|never|avoid(?:ing)?)\s+(?:[a-z-]+\s+)?"
                                  rf"(?:{'|'.join(_OFF_MOODS)})\b", re.IGNORECASE)
_MOOD_BEFORE: Final = re.compile(r"\b([a-z-]+)\s+mood\b", re.IGNORECASE)
_MOOD_LIST: Final = re.compile(r"\bmoods?:\s*([a-z-]+(?:\s*(?:/|&|\band\b)\s*[a-z-]+)*)",
                               re.IGNORECASE)
_NOT_A_MOOD: Final = frozenset({"a", "an", "the", "its", "their", "overall", "general",
                                "same", "this", "that", "of", "and", "steady", "consistent"})
_BPM: Final = re.compile(r"\b(\d{2,3})\s*-?\s*(?:bpm|beats per minute)\b", re.IGNORECASE)
_KEY: Final = re.compile(r"\b([A-G])(#|♯|b|♭|-sharp|-flat| sharp| flat)?[\s_-]*"
                         r"((?i:major|minor|maj|min))\b")
_SECONDS: Final = re.compile(r"\b(\d{2,4})\s*-?\s*(?:seconds?|secs?)\b", re.IGNORECASE)
_MINUTES: Final = re.compile(r"\b(\d+(?:\.\d+)?)\s*-?\s*(?:minutes?|mins?)\b", re.IGNORECASE)
_URL: Final = re.compile(r"https?://|\bwww\.|\b[a-z0-9-]+\.(?:com|net|org|io|fm|co|ai)\b",
                         re.IGNORECASE)
_ARTIST: Final = (re.compile(r"\b(?:in the style of|style of|inspired by|reminiscent of|"
                             r"sounds? like|feat\.|featuring)\b", re.IGNORECASE),
                  re.compile(r"\b(?:[Ll]ike|[àa] la)\s+(?:the\s+)?[A-Z]"))
_FOCUS: Final = re.compile(r"\bfocus\b", re.IGNORECASE)
FOCUS_WITHIN: Final = 250
"""Characters from the start in which the text must say "focus" (owner 2026-12-04: the
rewrites that left it out or buried it at the end came back as songs, not focus music)."""
PHRASES_MAX: Final = 18
"""Comma-separated phrases a text may have: the tool follows a short text better than a
long one (owner 2026-12-14, after reading Suno's guides)."""
EXCLUDE_MAX: Final = 6
"""Items of an Exclude text that are kept (the same reason)."""
_FOREGROUND_OPENING: Final = re.compile(
    r"\b(?:lead|solo|melod\w*|arpeggi\w*|riff|hook|theme|tune)\b", re.IGNORECASE)
"""Words that put a melody in front when they are in the text's first phrase."""
_FOREGROUND: Final = re.compile(
    r"\b(?:melody|lead)[-\s]first\b|\bcatchy\b|\bsoaring\b|\bfront\s+and\s+cent(?:er|re)\b"
    r"|\bprominent\s+(?:lead|melody)\b|\bhook[-\s]driven\b|\bsing-?along\b"
    r"|\bcall[-\s]and[-\s]response\b|\banswering\s+melod\w*", re.IGNORECASE)
_FOREGROUND_NEGATED: Final = re.compile(
    r"\b(?:no|not|never|without|avoid(?:ing)?)\s+(?:a\s+)?(?:[a-z-]+\s+)?"
    r"(?:catchy|soaring|prominent|hook[-\s]driven|sing-?along)\b(?:\s+(?:lead|melody|hook))?",
    re.IGNORECASE)


def normal_key(text: str | None) -> str | None:
    """``"D_minor"``, ``"d minor"``... as ``"D minor"``; ``None`` when no key is named."""
    found = _KEY.search((text or "").replace("_", " "))
    if found is None:
        return None
    note, accidental, mode = found.groups()
    sign = "#" if accidental and ("#" in accidental or "♯" in accidental or "sharp" in accidental) \
        else "b" if accidental else ""
    return f"{note}{sign} {'major' if mode.lower().startswith('maj') else 'minor'}"


def _artist_problem(text: str) -> str | None:
    if any(pattern.search(text) for pattern in _ARTIST):
        return "names an artist or a style of someone (\"in the style of\", \"like ...\")"
    try:
        from ..protected_artists import load_protected_artist_policy

        screening = load_protected_artist_policy().screen(text)
    except Exception:  # noqa: BLE001 - the patterns above still apply
        return None
    return "names a protected artist" if screening.blocked else None


def styles_problem(text: str, facts: Facts) -> str | None:
    """Why Claude's Styles (or Prompt) text cannot be used, or ``None``."""
    if len(text) > TEXT_LIMIT:
        return f"is more than {TEXT_LIMIT} characters ({len(text)})"
    if not text.strip():
        return "is empty"
    if not _INSTRUMENTAL.search(text):
        return "does not say instrumental"
    if not _NO_VOCALS.search(text):
        return "does not say no vocals"
    vocal = _VOCAL_WORD.search(_VOCAL_NEGATED.sub(" ", text))
    if vocal:
        return f"names a vocal part ({vocal.group(0)!r})"
    allowed = {*MOODS, *(m.lower() for m in facts.moods)}
    named = [m.group(1) for m in _MOOD_BEFORE.finditer(text)]
    for listed in _MOOD_LIST.finditer(text):
        named += re.split(r"\s*(?:/|&|\band\b)\s*", listed.group(1).strip())
    off = [m for m in named if m and m.lower() not in allowed | _NOT_A_MOOD]
    off_word = _OFF_MOOD.search(_NEGATED_WORD.sub(" ", text))
    if off or off_word:
        return (f"names a mood outside {', '.join(sorted(allowed))} "
                f"({(off or [off_word.group(0) if off_word else ''])[0]!r})")
    for found in _BPM.finditer(text):
        if facts.bpm is None or int(found.group(1)) != facts.bpm:
            return f"changes the tempo to {found.group(1)} BPM (the spec says {facts.bpm})"
    for found in _KEY.finditer(text.replace("_", " ")):
        named_key = normal_key(found.group(0))
        if named_key != facts.key:
            return f"names the key {named_key} (the spec says {facts.key or 'no key'})"
    if facts.seconds is not None:
        for found in _SECONDS.finditer(text):
            if int(found.group(1)) != facts.seconds:
                return f"changes the length to {found.group(1)} seconds ({facts.seconds})"
        for found in _MINUTES.finditer(text):
            if abs(float(found.group(1)) * 60 - facts.seconds) > 30:
                return f"changes the length to {found.group(0)} ({facts.seconds} seconds)"
    if _URL.search(text):
        return "contains a URL"
    artist = _artist_problem(text)
    if artist:
        return artist
    foreground = _foreground_problem(text)
    if foreground:
        return foreground
    phrases = len([part for part in text.split(",") if part.strip()])
    return f"has {phrases} phrases (at most {PHRASES_MAX})" if phrases > PHRASES_MAX else None


def _foreground_problem(text: str) -> str | None:
    """Why the text would make a song rather than focus music (owner 2026-12-04)."""
    if not _FOCUS.search(text[:FOCUS_WITHIN]):
        return f"does not say focus in its first {FOCUS_WITHIN} characters"
    opening = _FOREGROUND_OPENING.search(text.split(",", 1)[0])
    if opening:
        return f"opens with a melody in front ({opening.group(0)!r} in the first phrase)"
    foreground = _FOREGROUND.search(_FOREGROUND_NEGATED.sub(" ", text))
    if foreground:
        return f"asks for a melody in front ({foreground.group(0)!r})"
    return None


def exclude_problem(text: str) -> str | None:
    """Why Claude's Exclude styles text cannot be used (it may name vocals: excluding
    them is the point), or ``None``."""
    if len(text) > TEXT_LIMIT:
        return f"Exclude is more than {TEXT_LIMIT} characters"
    if _INSTRUMENTAL.search(text):
        return "Exclude names the instrumental itself"
    if _URL.search(text):
        return "Exclude contains a URL"
    problem = _artist_problem(text)
    return None if problem is None else f"Exclude {problem}"


# -- P4's sheets and records -----------------------------------------------------------------
```

#### Example: a real song sheet the owner received (Suno)

```text
PLM songs to make on suno.com for track trk_d625d19f0f545124
Suno Advanced mode, model v6. Paste the Styles text into Styles and
the Exclude styles into Exclude. Pick the better of Suno's two clips,
download it as WAV and save it in this folder under the name given.
Plan: gen_plan_1ff8efc8be655660

--- Song 1 ---
Save as: trk_d625d19f0f545124-v1.wav
Instrumental: yes
Length: about 210 seconds
Accepted length: 1:30 to 5:00 (a song outside it is not imported)
Styles (230 characters; paste all of it into Styles):
downtempo synth focus music, focused mood, subtle filtered layer, clean soft glow, smooth warm sub, no drums, soft wurlitzer piano in the background, free-time interlude, low energy, 81 BPM, key of G minor, instrumental, no vocals
Exclude styles: vocals, catchy hook, melody-first opening, sudden loud accents, harsh distortion
```

#### Example: the same sheet's record (template text vs Claude's text)

```json
{
 "director": {
  "at": "2026-12-14T12:58:34.736061+00:00",
  "model": "claude-sonnet-5",
  "reason": null,
  "review": "Each of the 27 tracks pairs a unique lead voice (analog lead, felt piano, vibraphone, music box, glass pluck, marimba, flute, brass, harp, bell, celeste, nylon guitar, mellotron, clarinet, kalimba, trumpet, string pluck, woodwind, xylophone, chimes, clean guitar, cello, violin, pan flute, rhodes, wurlitzer) with its own pad/texture, bass tone, drum feel and groove, so no two songs share the same arrangement even when key or mood repeats; the four G-minor cues drop drums entirely for a drumless free-time feel to add a distinct arrangement type. Compared with the last two videos, these prompts d"
 },
 "plan_id": "gen_plan_1ff8efc8be655660",
 "provider": "suno",
 "songs": {
  "v1": {
   "lines": [
    "Styles (230 characters; paste all of it into Styles):",
    "downtempo synth focus music, focused mood, subtle filtered layer, clean soft glow, smooth warm sub, no drums, soft wurlitzer piano in the background, free-time interlude, low energy, 81 BPM, key of G minor, instrumental, no vocals",
    "Exclude styles: vocals, catchy hook, melody-first opening, sudden loud accents, harsh distortion"
   ],
   "prompt": "mood: focused. energy shape: slow breathing dynamics. texture: warm tape saturation. scene: soft sunrise haze. foreground lead: fm_electric_piano. instrument palette: warm_sub_bass, downtempo_drums, slow_sweep_pad. production approach: soft_saturated. groove: soft shuffled pulse. melodic character: slow long tones with long rests. harmonic motion: open intervals and delayed resolutions. arrangement progression: slow fade in, slow fade out. hook character: atmospheric. section structure: loop_progression. harmonic key: G_minor. 81 BPM. energy: low. downtempo synth focus electronic. for study_focus, focus. instrumental, no vocals. mix balance: background listening, the melody sits back behind the pads, soft muted kick, warm round bass low in the mix, nothing that grabs attention, dynamic master with headroom, peaks well below full scale.",
   "stem": "trk_d625d19f0f545124-v1",
   "template_lines": [
    "Styles (369 characters; paste all of it into Styles):",
    "downtempo synth focus electronic, focused mood, warm tape saturation, soft saturated production, warm sub bass, downtempo drums, slow sweep pad, soft fm electric piano in the background, soft shuffled pulse, slow long tones with long rests, low energy, 81 BPM, key of G minor, instrumental, no vocals, background listening, soft muted kick, nothing that grabs attention",
    "Exclude styles: vocals, catchy hook, prominent lead melody, punchy kick, booming or distorted bass, sudden loud accents"
   ],
   "template_prompt": "downtempo synth focus electronic, focused mood, warm tape saturation, soft saturated production, warm sub bass, downtempo drums, slow sweep pad, soft fm electric piano in the background, soft shuffled pulse, slow long tones with long rests, low energy, 81 BPM, key of G minor, instrumental, no vocals, background listening, soft muted kick, nothing that grabs attention",
   "written_by": "claude"
  }
 },
 "written_by": "claude"
}
```


---

# Part 6. Titles and description lines (for context)

#### `packages/plm_platform/dashboard/director_packaging.py (lines 100-250)`

Title rules and Claude's packaging request.

```python
def title_problem(title: str, *, genre: str, conflicts: Callable[[str], Sequence[str]],
                  taken: Sequence[str] = ()) -> str | None:
    """Why a title of Claude's cannot be offered, or ``None``. ``conflicts`` is P6's title
    check over the channel's recent titles; ``taken``: titles already accepted."""
    if not title.strip():
        return "is empty"
    if len(title) > TITLE_LIMIT:
        return f"is more than {TITLE_LIMIT} characters ({len(title)})"
    if "<" in title or ">" in title:
        return "has < or >, which YouTube refuses"
    if _URL.search(title):
        return "contains a URL"
    artist = _artist_problem(title)
    if artist:
        return artist
    claim = _CLAIM.search(title)
    if claim:
        return f"makes a claim or reads as sleep or meditation ({claim.group(0)!r})"
    for pattern, why in _FORMULAS:
        if pattern.search(title):
            return why
    bait = _CLICKBAIT.search(title)
    if bait:
        return f"uses a clickbait word ({bait.group(0)!r})"
    if _LENGTH.search(title):
        return "states the length (owner 2026-12-14: viewers see it already)"
    feature = _FEATURE.search(title)
    if feature:
        return f"states a feature ({feature.group(0)!r}; owner 2026-12-14: not in titles)"
    narrow = _NARROW.search(title)
    if narrow:
        return (f"names a narrow activity ({narrow.group(0)!r}); titles speak to the "
                "widest audience")
    if not _has_genre(title, genre):
        return f"does not name the genre {genre!r}"
    if not _words(title) & _USE_WORDS:
        return "names no use word (focus, deep work, studying, reading, writing...)"
    opening = _OPENING.split(title, maxsplit=1)[0]
    if not (_has_genre(opening, genre) or _words(opening) & _USE_WORDS
            or _LENGTH.search(opening)):
        return "opens with a scene or hook, not the function, genre or length"
    from media_factory.metadata.packaging import title_skeleton

    for other in taken:
        if (len(_words(title) ^ _words(other)) <= 2
                or title_skeleton(title) == title_skeleton(other)):
            return f"is too like the title {other!r} offered with it"
    found = list(conflicts(title))
    return found[0] if found else None


def line_problem(line: str) -> str | None:
    """Why one of Claude's two description lines cannot be offered, or ``None``."""
    if not line.strip():
        return "is empty"
    if len(line) > LINE_LIMIT:
        return f"is more than {LINE_LIMIT} characters ({len(line)})"
    if "<" in line or ">" in line:
        return "has < or >, which YouTube refuses"
    if _TIMESTAMP.search(line):
        return "has a timestamp (the chapters stay in the tracklist)"
    if re.search(r"\btrack\s?list\b", line, re.IGNORECASE):
        return "mentions the tracklist (it stays below the two lines)"
    if _URL.search(line):
        return "contains a URL"
    if "#" in line:
        return "has a hashtag (the hashtags stay at the end)"
    claim = _CLAIM.search(line)
    if claim:
        return f"makes a claim or reads as sleep or meditation ({claim.group(0)!r})"
    return _artist_problem(line)


def with_lines(description: str, lines: Sequence[str]) -> str:
    """``description`` with its first two lines replaced and every other line kept."""
    return "\n".join([*lines, *description.split("\n")[2:]])


# -- the request ----------------------------------------------------------------------------

PACKAGING_SYSTEM: Final = (
    "You write the YouTube packaging text of one video of a channel of instrumental "
    "deep-focus electronic music for work and study: three title options (A, B, C, for "
    "YouTube's Test & Compare) and the first two lines of its description. The channel's "
    "goal is the widest audience, so titles speak to anyone who studies, works, reads or "
    "writes: never the length (no \"2 Hours\", \"48 Minutes\"), never \"No Lyrics\", "
    "\"No Vocals\" or \"Instrumental Only\", and never a narrow activity most viewers do "
    "not do (coding, programming, night shift). Titles lead with what the video is for "
    "and what it sounds like (the function and the genre), never a poetic scene line or "
    "story hook first. Every title names the given genre exactly and at least one use "
    "word (focus, deep work, studying, reading, writing, working, concentration, "
    "productivity, flow), has at most 100 characters, no artist names or \"in the style "
    "of\", no \"Official Mix\", \"Full Album\", volume numbers or lo-fi, no clickbait "
    "(best, ever, ultimate, secret, exclamation or question marks), no claims (Hz, "
    "brainwaves, ADHD, memory, binaural, healing) and no sleep, relaxation or meditation "
    "words. The three titles use three different formats and differ clearly from each "
    "other and from the channel's recent titles (not one format with words swapped); "
    "lean towards what got clicked (higher CTR) and away from titles whose packaging "
    "verdict was poor; follow the owner's notes. Description line 1: the scene, the length "
    "and the main search words; line 2: secondary search words and that there are no "
    "vocals. Each line one sentence of at most 250 characters, with no timestamps, links, "
    "hashtags or tracklist (those stay below the two lines unchanged). Answer only with "
    "the requested JSON.")

PACKAGING_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {
        "titles": {"type": "array", "items": {"type": "string"}},
        "description_lines": {"type": "array", "items": {"type": "string"}},
        "review": {"type": "string"}},
    "required": ["titles", "description_lines", "review"]}


@dataclass(frozen=True, slots=True)
class PackagingBrief:
    genre: str
    direction: dict[str, Any]
    titles: list[str]
    """P6's titles (the template)."""
    lines: list[str]
    """The description's first two lines as P6 wrote them (the template)."""
    notes: list[str]
    history: list[dict[str, Any]]
    conflicts: Callable[[str], Sequence[str]]
    """P6's title check over channel memory (this package left out)."""


def packaging_prompt(brief: PackagingBrief) -> str:
    return (
        "Write three titles and the first two description lines of this video.\n\n"
        f"Video: {json.dumps(brief.direction, ensure_ascii=False)}\n\n"
        f"Genre to name in every title: {json.dumps(brief.genre)}\n\n"
        "P6's titles (from fixed formats; write your own): "
        f"{json.dumps(brief.titles, ensure_ascii=False)}\n\n"
        "The description's first two lines now (replace these two): "
        f"{json.dumps(brief.lines, ensure_ascii=False)}\n\n"
        f"The owner's notes on this video: {json.dumps(brief.notes, ensure_ascii=False)}\n\n"
        "The channel's recent videos, newest first, with their YouTube results (ctr_pct: "
        "click-through rate in percent; packaging_verdict \"packaging\": the picture and "
        "title were shown but few clicked) and the owner's notes on them:\n"
        f"{json.dumps(brief.history, ensure_ascii=False, indent=1)}\n\n"
        "Return titles (three), description_lines (two) and review: one or two sentences "
        "on how the titles differ from each other and from the recent ones, and what you "
        "took from the results.")


def _results(row: VideoMemory, performance: Mapping[str, Any]) -> dict[str, Any]:
    results = row.results
    verdict = ((performance.get(row.youtube_video_id or "") or {}).get("verdict") or {})
    latest = verdict.get("latest") or {}
    ctr = None if results is None else results.click_through_rate
```


---

# Appendix: the project's CLAUDE.md (rules every session follows)

```markdown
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
```
