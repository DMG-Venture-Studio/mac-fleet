# skip-turn-on

When may `fleet test` start leaving out the tests nothing has changed for, instead of only reporting them? Options: per repository, by its owner, once the stored record shows enough report-only runs in which no test called skippable failed; automatically once that record is met; or never, so the report stays advice. It matters because skipping too early can hide a real failure until the next full run, and never skipping gives no time back.

Recommendation: per repository, by its owner, and fleet refuses the switch until the record shows 20 report-only runs, at least 10 of them after a source edit, with no hidden failure; a later hidden failure turns skipping off again. The counts are proposals until the gate is planned.
