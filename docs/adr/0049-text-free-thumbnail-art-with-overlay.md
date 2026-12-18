# ADR-0049: Text-free thumbnail art, phrase drawn at import

**Status:** accepted (owner, 2026-12-18)

## Context

The thumbnails got about 2% clicks, and the owner said of the latest three, "even I
wouldn't click". An outside review of
`docs/handoff/2026-12-18-thumbnail-and-music-prompt-extract.md` found:

* The style guide's rules (meta-instructions and "no X, no Y" lists, about 75 words) were
  appended to every Nano Banana Pro prompt. They diluted the picture and made sterile
  renders.
* The guide asked for thin, spaced letters, charcoal palettes and empty rooms, which
  disappear at phone size in dark mode.
* Banning people removed what makes the winners work. A back-view figure with
  headphones lets the viewer imagine themself in the scene.
* An unbranded one-object "meme" (a pencil) looks like stock art. The winners in that
  look rely on brands, which the channel never shows.
* One image served as both the bold thumbnail and the calm, text-free video still.

## Decision

* **Guide 2026-12-18** (`services/media_factory/thumbnail_art/styles.json`):
  * vivid warm-against-cool light with one focal subject;
  * back-view silhouettes or distant figures are welcome, never a face or close-up hands;
  * the meme style is removed and a train-window look is added;
  * style ids are kept, so P2's history and channel memory still apply.
* **A prompt is the scene only.** The image has no text, and the rules are not appended.
  The Claude art director gets the rules as context, along with two gold-standard
  example prompts, and answers scene, phrase and `text_zone` (`upper_left`,
  `upper_right` or `top`). The phrase is at most 20 characters.
* **The import draws the phrase** (`thumbnail_art/overlay.py`):
  * a soft dark gradient over the zone;
  * the phrase in Bebas Neue (SIL OFL, `fonts/OFL.txt`), pure white, no outline, with a
    soft shadow;
  * the text is about a third of the frame wide, and no taller than 27% of the frame
    height;
  * one centred line in `top`, and one or two lines at the sides, whichever is larger.
  The still video is rendered from the clean image. A job from an older guide has no
  zone, so its images, which already carry their text, are not drawn on again.
  `layout_version` records `+overlay-v1`.
* `director_packaging.title_problem` lets one of the three Test & Compare titles open
  with a short focus hook (at most 4 words, then a dash), for Browse and Suggested
  reach.

The owner still sees every thumbnail at the approve step before anything is published.

## Consequences

Thumbnail text can be restyled in code without making the images again. Overlay sizes
are constants in `overlay.py` (`WIDTH_SHARE`, `HEIGHT_CAP`). Not done yet: iterating
inside a look that wins a Test & Compare, instead of three different looks every time
(review §4.2).
