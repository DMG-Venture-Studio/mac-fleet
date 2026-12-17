# pg-template-server-source

Which Postgres the per-worker database service runs: the repository's own container image, or one installed with MacPorts. It matters because the version and extensions (PostGIS) must match what the repository's tests use, or a test passes on a worker and fails elsewhere.

Recommendation: the repository's own container image, because its tests then see exactly the version and extensions they see today.
