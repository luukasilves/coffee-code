# Estonian Riigikogu Draft Legislation MCP Server

This project builds a small MCP server around the official Riigikogu open data
API. It is inspired by Apsakaleidja: a tool for finding mistakes and
inconsistencies in Estonian draft legislation.

The first version focuses on the data layer:

- search active draft bills
- fetch one bill's metadata and document list
- download DOCX bill text and explanatory memorandum documents
- assemble analysis context for an AI model
- provide a clear review rubric for legislative quality checks

## Data Source

Official API base URL:

```text
https://api.riigikogu.ee
```

Endpoints used:

- `GET /api/volumes/drafts`
- `GET /api/volumes/drafts/{uuid}`
- `GET {download.href}` from `texts[].file._links.download`

The Riigikogu API asks callers to stay within 1 request per second. This server
includes a simple rate limiter.

## Install

From this directory:

```bash
pip install -r requirements.txt
```

## Run

```bash
python server.py
```

This starts a stdio MCP server. MCP clients such as Codex, Claude Code, Claude
Desktop, Gemini CLI, or the MCP Inspector can launch it with that command.

## Quick Smoke Tests

These commands are optional, but useful while developing in Codespaces.

Check Python syntax:

```bash
python -m py_compile server.py
```

Check that dependencies import:

```bash
python -c "import fastmcp, httpx, mammoth; import server; print('ok')"
```

Try a small live API search:

```bash
python -c "import asyncio, server; print(asyncio.run(server.search_draft_bills(size=2)))"
```

If the live API call fails with a DNS or connection error, the Codespace may
need network access enabled for that command.

## Tools

### `search_draft_bills`

Searches draft bills. By default it uses:

```text
proceedingStatus=IN_PROCESS
```

That returns bills currently under deliberation.

Example user questions:

- "List the newest Estonian draft bills currently in process."
- "Find active draft bills about language policy."
- "Search Riigikogu bills with the word energy in the title."

### `get_draft_bill`

Fetches details for one draft bill by UUID, including available text documents.

Example user questions:

- "Show me the metadata and documents for this draft bill."
- "Which document links are available for this bill?"

### `get_bill_analysis_context`

Downloads DOCX documents for the bill text (`eelnõu`) and explanatory memorandum
(`seletuskiri`), converts them to text, and returns this structure:

```text
SISSEJUHATUS:
{introduction}

EELNÕU TEKST:
{bill text}

SELETUSKIRI (ainult kontekstiks):
{explanatory memo}

SELETUSKIRJA KOKKUVÕTE:
{summary}
```

Example user questions:

- "Prepare this bill for legal consistency review."
- "Analyze this draft bill for broken references and contradictions."

### `explain_legislative_review_rubric`

Returns the issue categories and high/medium/low risk rubric.

## Limitations

- This server does not make legal conclusions by itself. It prepares official
  bill data and review instructions for an AI client.
- The review rubric is a quality-control aid, not legal advice.
- DOCX parsing is handled by `mammoth`; PDF or other file formats are not parsed
  in this first version.
- The server depends on the official Riigikogu API being reachable.
