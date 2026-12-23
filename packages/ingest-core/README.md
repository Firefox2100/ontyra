# ontyra-ingest-core

The ingestion engine shared by the [`ontyra-ingest`](../../integrations/ingest/README.md) client
and the daemon's ingest worker: parsers, chunking, grounding, extraction profiles and the model
client. It imports neither `ontyra` nor an integration and reads no environment variables.

```bash
uv run pytest
uv run ruff check . && uv run pyright
```
