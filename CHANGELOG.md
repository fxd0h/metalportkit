# Changelog

## Unreleased

- `runkit`: short timing jobs no longer close the queue while a long job runs. At most one quiet slot in `[jobs] slot_every_s` (1200); it closes the queue when all that
  runs ends within the length of the slot, or after `drain_patience_s`. While it is closed, a job that ends before the last running one still starts. `runkit jobs` says when the
  next slot opens and who is in it.
- `runkit-experiment`: adapter key `judges`. `picture` and `memory` are booked in the queue by their memory and close it no longer; they give no verdict on
  speed. `time` closes the queue without a `busy_pattern`.
