# ADR-0047: The automatic style choice follows YouTube results

- Status: accepted (owner, 2026-12-04)
- Related: ADR-0045 (growth spec, the daily decision rules), ADR-0044 (identity),
  variety plan 2026-11-28 (finding 11, step 1.2)

## Context

The owner asked whether "Let P2 pick" was right and whether "avoid the last 3 videos'
styles" was the best the system could do. A trace of the code (2026-12-04) found:

- P2 picks a P1 arm by a Thompson draw per arm. Its only learning input is P9's
  `normalized_reward` at the 28-day horizon, and `ar.ar_reward_observation` had **no
  row**: the four runs that reached LEARN were the 2026-10-18 gate runs, whose results
  never reached the live P2, and the first live video's 28 days end on 2026-12-15. Live
  arm posteriors are the P1 priors (means 0.39-0.75, draw spread about 0.28), so the pick
  was mostly chance among styles not used by the last 3 videos.
- 21 of the brand's 47 selectable arms name no sub-style. For those P3 chose the style
  by rotation (never-used first, a hash among equals), with no result data.
- The variety plan's finding 11 ("performance reaches almost nothing") was only half
  closed: step 1.2 stored CTR, view duration and the spec's verdicts per video and day
  (`analytics.video_verdicts_daily`), but nothing fed them back into the style choice.

## Decision

`plm_platform.channel_performance` scores each sub-style from the newest verdict row of
every measured video (3 days or older), using the growth spec's measure, **watch minutes
per 1,000 impressions** (1,000 x CTR x average view minutes):

- each video's `ln(wti / channel median)`, weighted by `impressions / (impressions + 500)`,
  into a normal-normal posterior per sub-style (prior mean 0, variance 0.25; per-video
  variance 0.5). A video seen 56 times moves its style far less than one seen 1,300 times;
  a style never made keeps the wide prior, which is the exploration;
- **P2**, when it picks: one seeded draw per sub-style (its own stream, the arm draws are
  unchanged), adding `0.15 x clamp(draw, -1, 1)` to each arm of that style
  (`CHANNEL_PERFORMANCE_APPLIED`);
- **P3**, for an arm that names no style: a Thompson draw among the styles outside the
  last `PLM_MEMORY_SUBGENRE_WINDOW` (3) videos, seeded by the directive. Without any
  measured video the old rotation stays;
- the spec's `double_down` verdict ("make 2-3 sibling videos") on a style's newest video
  exempts that style from the recent-styles rule (`SUBGENRE_DOUBLE_DOWN`);
- the Studio's Start menu says "Automatic: favour styles that did well on YouTube, skip
  the last 3 videos' styles" and shows each style's result against the channel average.

P2's own 28-day reward is unchanged and adds to this once it arrives (first due
2026-12-15).

## Limits

- On 2026-12-04 three styles had results, one video each. Against the channel median of
  266 watch minutes per 1,000 impressions (8 measured videos), their scores after the
  impression weighting were downtempo_synth 0.82x (1,305 impressions), ambient_breakbeat
  0.58x (816, 5 days old) and restrained_retro_future 1.08x (56 impressions; raw 5.3x).
  Four measured videos predate the pipeline and set only the median. The scores are weak
  until more videos are measured.
- The measure is per impression: a video YouTube barely showed (`starved`) can score
  high. The impression weight limits that; the spec's advice for `starved` is to rotate
  the series or scenario, not the style.
- The constants (0.15, 500, 0.25, 0.5) are judgment, to be revisited after about 20
  measured videos.

## Amendment 2026-12-14: score first-week watch minutes, not minutes per impression

The second limit above happened. By the 2026-12-13 report both restrained_retro_future
videos were starved (25 and 37 first-week impressions, against 880-1,281 for the other
styles), yet the style scored top (1.07x): the few viewers watched long. The owner asked
for Automatic to count how widely YouTube showed a style ("fix Automatic").

Each video is now measured by the **watch minutes it earned in its first week**:
`first_week_impressions x wti / 1000` (all impressions when the first-week count is
missing). That counts the click, the watch and YouTube's reach. Each video is weighted by
how much of its first week has passed, `min(age, 7) / 7`, instead of by impressions:
few impressions are now the finding, not noise. `HALF_WEIGHT_IMPRESSIONS` (500) is gone.

On the 2026-12-14 data (median 22.2 first-week minutes, 9 measured videos):
downtempo_synth 1.94x, ambient_breakbeat 1.37x, restrained_retro_future 0.63x.
`median_wti` is still reported for the Studio; the score's median is
`median_first_week_minutes`.

## Amendment 2026-12-14: retire a style that keeps losing

The owner asked whether the style list should be dynamic. The list stays fixed (seven
of ten styles are still untried), but a style that keeps losing now drops out of the
automatic pick: once it has 3 videos past their first week and even the upper end of its
score (one standard deviation above the mean) is below the channel's median, it is
retired. P3's Thompson pick leaves it out while another candidate remains, P2 gives its
arms the full penalty (-0.15), Claude's brief is not offered it, and the Start menu marks
it "retired". The owner can still pick it by hand. A style whose last verdict is
double_down is never retired.
