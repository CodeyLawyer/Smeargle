# Smeargle: MCP server for Swiss IGE decisions and guidelines

A read-only MCP server (Streamable HTTP, stateless, API-key protected) that gives an AI agent
(e.g. Microsoft Copilot Studio, Claude) search and read access to the public decisions and
examination guidelines of the Swiss Federal Institute of Intellectual Property (IGE): opposition
decisions, cancellation decisions and the guidelines on trade marks, patents and designs. A weekly
crawler builds a SQLite full-text index (FTS5); the server only reads it. Trade-mark examination
is out of scope.

> **Disclaimer: use and copying at your own risk.** The software is provided "as is", without
> warranty of any kind and without any liability of the author, to the extent permitted by law
> (see sections 7 and 8 of the [Apache License 2.0](LICENSE)). In particular:
> - Independent, privately operated project, not affiliated with the IGE or any other authority.
> - Results are extracts of public documents, not legal advice and not legally binding. They may
>   be incomplete, outdated or wrong; always check the original.
> - You are responsible for operating it lawfully: check the terms of use of the sources before
>   you run it, in particular for public or commercial reuse, and comply with data protection law
>   (published decisions can contain personal data) and your organisation's rules. See
>   [`docs/legal-gate.md`](docs/legal-gate.md) for the open legal questions of the original operator.
> - You are responsible for securing your own deployment (keys, network, updates).

## Tools

| Tool | What it does |
|---|---|
| `search_decisions(query, language?, type?, ...)` | Full-text search over decisions, with snippets |
| `get_decision(id, offset?, max_chars?)` | Full text of one decision, paged |
| `list_decisions(type?, year?, ...)` | Lists decisions |
| `resolve_citation(text)` | Resolves a citation (e.g. a case number) to a decision |
| `search_guidelines(query, area, language?, ...)` | Full-text search over the guidelines of one area |
| `get_guideline_section(id, offset?, max_chars?)` | One guideline section, paged |
| `list_updates(since?, limit?, offset?)` | New or changed documents in the index |
| `sources_overview()` | Sources, document counts and index state |

Every answer carries a notice (no legal advice, check the original). A search that finds nothing
for all terms widens to any term and says so (`match: any_term`). Errors are returned with
`isError: true`.

## Architecture

- `smeargle/server.py`: MCP server and Starlette app. Deny-by-default: only `/`, `/health` and
  `/status` are public, everything else needs an `x-api-key` header. Per-user rate limit.
- `smeargle/crawler.py`: indexer loop (robots.txt respected, fixed delay, identifying User-Agent).
- `smeargle/store.py`: SQLite with FTS5. Keys are stored as SHA-256 hashes (`scripts/keys.py`).
- Two Docker targets from one `Dockerfile` (`server`, `crawler`), plus a `test` target for CI.

## Run locally

Requires Python 3.12 or newer.

```bash
python -m venv .venv
. .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env            # then edit; never commit real values
pytest -q
```

Start the crawler once to fill the index, then the server. Set `CRAWLER_CONTACT` to a monitored
address of your own: it appears in the crawler's User-Agent, so the site operator can reach you.

```bash
export CRAWLER_CONTACT=you@example.org SMEARGLE_DATA_DIR=./data
python -m smeargle.crawler          # use --loop for the weekly cycle
python scripts/keys.py create alice # prints the key once; it is stored only as a hash
python -m smeargle.server           # 127.0.0.1:8000, MCP endpoint at /mcp
```

Call the server with the header `x-api-key: <key>`. Never paste keys into chat tools, tickets or logs.

## Deployment

Docker Compose with a reverse proxy in front, no published port. The runbook (German) is
[`deploy/DEPLOY.md`](deploy/DEPLOY.md); configuration templates are the `.env.*.example` files.
The CI builds the images and smoke-tests the server image (`scripts/smoke_image.sh`).

## Documents

- [`docs/legal-gate.md`](docs/legal-gate.md): legal and data-protection checklist (German)
- [`docs/incident-response.md`](docs/incident-response.md): incident plan (draft, German)
- [`docs/open-points.md`](docs/open-points.md): open points and audit results (German)
- [`SECURITY.md`](SECURITY.md): how to report a vulnerability

## Licence

Apache License 2.0, see [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE). The licence covers the source
code only, not the documents of third parties that the software indexes.
