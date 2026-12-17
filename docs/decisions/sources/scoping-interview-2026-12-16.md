# Source: the scoping interview

Recorded 2026-12-16. The questions asked and Fili's answers, verbatim, with the options
offered and not chosen listed under each question. The decision record `project-scope` cites
this text; it is never edited after it is written.

---

Asked in one round, on 2026-12-16, after the owner's own request to run mac-fleet's work through the harness unattended.

1. Vision (drafted from the session: extra compute any session reaches for, never blocking; today one machine and idle workers; not a scheduler or cloud; failure: ceremony costing more than it saves; gates #44, #45, #46, #47, #48, #38; #43 out). Options: Yes / Close, I'll correct it. Answer: close, with a correction that decision rights belong in the serial-build harness and the root CLAUDE.md, not in mac-fleet.
2. Who runs each gate's demo? Options: Agent demos plus one stage demo (Recommended) / Owner demos the database template and race only / Owner demos every gate. Answer: Agent demos plus one stage demo.
3. Standing approvals (multi-select): push and merge once CI is green; release and run fleet up; delete stale worktrees and branches; approve clean plans under a standing order. Answer: all four.
4. Gates in flight: One at a time for now (Recommended) / Several in flight now. Answer: Several in flight now.
