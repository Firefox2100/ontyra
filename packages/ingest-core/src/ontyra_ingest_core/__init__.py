"""The ingestion engine shared by `ontyra-ingest` and the daemon's worker.

It imports neither `ontyra` nor an integration and reads no environment variables: each
program builds an `Options` and passes it in."""
