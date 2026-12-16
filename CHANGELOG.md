# Changelog

## 0.3.0

Not yet released to PyPI.

### Added

- All 11 tools declare the four standard MCP tool annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`), plus a title and a description for every parameter.
- Three reference resources: `ultravox://capabilities` (generated from the registry), `ultravox://guide/workflows` and `ultravox://reference/safety`.
- Every list result carries an additive `meta` object: `returned`, `requested_limit` and `has_more`. `list_calls` also carries `next_cursor`.
- Server instructions now state scope, paging limits, write and delete behaviour and error handling.
- Install snippets for three more MCP clients in the README.

### Changed

- Error messages have one shape, `CODE: what happened. What to do next.`, with the codes `AUTH_FAILED`, `PERMISSION_DENIED`, `NOT_FOUND`, `VALIDATION_ERROR`, `RATE_LIMITED`, `UPSTREAM_ERROR`, `TIMEOUT` and `UNSUPPORTED`. Clients that matched the earlier wording need updating.
- `create_call` accepts only `FIRST_SPEAKER_AGENT` or `FIRST_SPEAKER_USER` for `first_speaker`.
- The three prompts keep their names and use the sections Goal, Steps, Coverage, Output and Limits. `provision_intake_call` opens every drafted greeting with the four-line AI receptionist disclosure. `review_tool_inventory` reports tool usage as unknown and no longer suggests edits, because tools cannot be updated here.
- `ultravox://security-notes` now returns the same content as `ultravox://reference/safety`.
- `ultravox://voices` and `ultravox://tools` describe themselves as the first page, up to 100 rows.
- `ultravox-mcp-verify` chooses its fallback check from the error class instead of the message text.

### Fixed

- An HTTP 200 body that holds only an `error` or `errors` value, with no record or page fields, is now an `UPSTREAM_ERROR` in tools and live resources instead of a successful result. The vendor's error text is never shown.
- An HTTP 200 body that is not JSON after a create now reports that the outcome is unknown and asks for a check before repeating, instead of "Retry later". The request is sent once and never replayed.

## 0.2.0

- Initial public release: 11 tools, three prompts and three resources over stdio.
