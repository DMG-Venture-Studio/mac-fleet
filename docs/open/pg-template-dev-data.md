# pg-template-dev-data

Whether fleet also restores a repository's dev data dump onto workers, beyond the empty migrated template. It matters because the target repository's own rule says its dev database is never restored on a worker, and only the owner can change that rule.

Recommendation: no; build only the empty migrated template, and leave restoring dev data for later.
