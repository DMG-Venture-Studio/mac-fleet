# idle-lane-expiry

When a booked lane has used no CPU for a long time, should fleet only stop counting it as using CPU threads, or also end it?

Why it matters: ending it frees its memory and its lane for good, but an agent lane waiting on a network answer or a person also uses no CPU, and ending it loses that work. Counting it at what it measurably uses frees its threads for new work without ending anything.

Recommendation: count, never end, a lane whose job is running; end only a reservation whose hand-off never started (the job never ran), once its lease runs out. The gate `lane-sizing-by-use` builds that unless the owner answers otherwise.
