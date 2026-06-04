from __future__ import annotations

import asyncio
import io
import json
import time
from typing import Any
from urllib.parse import urlencode, urljoin

import httpx
import mammoth
from fastmcp import FastMCP


BASE_URL = "https://api.riigikogu.ee"
USER_AGENT = "coffee-code-riigikogu-mcp/0.1"

mcp = FastMCP("Estonian Riigikogu Draft Legislation")

_request_lock = asyncio.Lock()
_last_request_at = 0.0
_details_cache: dict[str, dict[str, Any]] = {}
_document_text_cache: dict[str, dict[str, Any]] = {}


async def _respect_rate_limit() -> None:
    """Riigikogu asks clients to stay at or below 1 request per second."""
    global _last_request_at
    async with _request_lock:
        elapsed = time.monotonic() - _last_request_at
        if elapsed < 1.05:
            await asyncio.sleep(1.05 - elapsed)
        _last_request_at = time.monotonic()


def _absolute_url(path_or_url: str) -> str:
    if path_or_url.startswith("http://") or path_or_url.startswith("https://"):
        return path_or_url
    return urljoin(BASE_URL, path_or_url)


def _clean_params(params: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        key: value
        for key, value in (params or {}).items()
        if value is not None and value != ""
    }


def _source_url(path: str, params: dict[str, Any] | None = None) -> str:
    url = _absolute_url(path)
    clean_params = _clean_params(params)
    if not clean_params:
        return url
    return f"{url}?{urlencode(clean_params, doseq=True)}"


async def _get_json(path: str, params: dict[str, Any] | None = None) -> Any:
    await _respect_rate_limit()
    async with httpx.AsyncClient(
        timeout=30.0,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT},
    ) as client:
        response = await client.get(_absolute_url(path), params=_clean_params(params))
        response.raise_for_status()
        return response.json()


async def _get_bytes(url: str) -> bytes:
    await _respect_rate_limit()
    async with httpx.AsyncClient(
        timeout=45.0,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT},
    ) as client:
        response = await client.get(_absolute_url(url))
        response.raise_for_status()
        return response.content


def _to_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, default=str)


def _first_present(data: dict[str, Any], keys: list[str]) -> Any:
    for key in keys:
        value = data.get(key)
        if value not in (None, ""):
            return value
    return None


def _page_items(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if not isinstance(data, dict):
        return []
    embedded = data.get("_embedded")
    if isinstance(embedded, dict) and isinstance(embedded.get("content"), list):
        return [item for item in embedded["content"] if isinstance(item, dict)]
    content = data.get("content")
    if isinstance(content, list):
        return [item for item in content if isinstance(item, dict)]
    items = data.get("items") or data.get("results")
    if isinstance(items, list):
        return [item for item in items if isinstance(item, dict)]
    return []


def _page_metadata(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {}
    if isinstance(data.get("page"), dict):
        page = data["page"]
        return {
            "page": page.get("number"),
            "size": page.get("size"),
            "total_elements": page.get("totalElements"),
            "total_pages": page.get("totalPages"),
            "first": page.get("number") == 0,
            "last": (
                page.get("number") is not None
                and page.get("totalPages") is not None
                and page["number"] >= page["totalPages"] - 1
            ),
        }
    return {
        "page": data.get("number") or data.get("page"),
        "size": data.get("size"),
        "total_elements": data.get("totalElements"),
        "total_pages": data.get("totalPages"),
        "first": data.get("first"),
        "last": data.get("last"),
    }


def _summarize_bill(row: dict[str, Any]) -> dict[str, Any]:
    leading_committee = row.get("leadingCommittee")
    if not isinstance(leading_committee, dict):
        leading_committee = {}
    return {
        "uuid": _first_present(row, ["uuid", "id"]),
        "number": _first_present(
            row,
            ["mark", "number", "volumeNumber", "draftNumber"],
        ),
        "title": _first_present(row, ["title", "name"]),
        "type": _first_present(row, ["draftTypeCode", "type", "volumeType"]),
        "proceeding_status": _first_present(
            row,
            ["proceedingStatus", "status", "proceedingStatusCode"],
        ),
        "active_stage": row.get("activeDraftStage"),
        "active_status": row.get("activeDraftStatus"),
        "active_status_date": row.get("activeDraftStatusDate"),
        "initiated": row.get("initiated"),
        "leading_committee": leading_committee.get("name"),
        "modified": _first_present(
            row,
            ["modified", "updatedAt", "lastModified", "lastUpdateDate"],
        ),
        "available_fields": sorted(row.keys()),
    }


def _get_texts(details: dict[str, Any]) -> list[dict[str, Any]]:
    for key in ["texts", "draftTexts", "documents"]:
        value = details.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    return []


def _document_title(document: dict[str, Any]) -> str:
    file_data = document.get("file") if isinstance(document.get("file"), dict) else {}
    title = (
        document.get("fileTitle")
        or document.get("title")
        or document.get("name")
        or file_data.get("fileTitle")
        or file_data.get("title")
        or file_data.get("name")
        or file_data.get("filename")
        or ""
    )
    return str(title)


def _download_href(document: dict[str, Any]) -> str | None:
    file_data = document.get("file") if isinstance(document.get("file"), dict) else {}
    links = file_data.get("_links") if isinstance(file_data.get("_links"), dict) else {}
    download = links.get("download")
    if isinstance(download, dict):
        href = download.get("href")
    else:
        href = download
    if not href:
        href = file_data.get("downloadUrl") or document.get("downloadUrl")
    return str(href) if href else None


def _summarize_document(document: dict[str, Any]) -> dict[str, Any]:
    file_data = document.get("file") if isinstance(document.get("file"), dict) else {}
    title = _document_title(document)
    return {
        "title": title,
        "type": _first_present(document, ["type", "textType", "documentType"]),
        "file_uuid": _first_present(file_data, ["uuid", "id"]),
        "mime_type": _first_present(file_data, ["mimeType", "contentType"]),
        "docx_hint": "docx" in title.casefold(),
        "download_href": _download_href(document),
    }


def _select_document(texts: list[dict[str, Any]], title_fragment: str) -> dict[str, Any] | None:
    fragment = title_fragment.casefold()
    matches = [
        document
        for document in texts
        if fragment in _document_title(document).casefold()
    ]
    if not matches:
        return None
    docx_matches = [
        document
        for document in matches
        if "docx" in _document_title(document).casefold()
    ]
    return docx_matches[0] if docx_matches else matches[0]


def _trim(value: Any, max_chars: int = 500) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if len(text) <= max_chars:
        return text
    return f"{text[:max_chars]}..."


async def _bill_details(uuid: str, lang: str) -> dict[str, Any]:
    cache_key = f"{lang}:{uuid}"
    if cache_key not in _details_cache:
        _details_cache[cache_key] = await _get_json(
            f"/api/volumes/drafts/{uuid}",
            {"lang": lang},
        )
    return _details_cache[cache_key]


async def _download_docx_text(
    document: dict[str, Any],
    max_chars: int,
) -> dict[str, Any]:
    href = _download_href(document)
    title = _document_title(document)
    if not href:
        return {
            "title": title,
            "download_href": None,
            "text": "",
            "warning": "No document download link was present in the API response.",
        }

    cache_key = href
    if cache_key not in _document_text_cache:
        content = await _get_bytes(href)
        result = mammoth.extract_raw_text(io.BytesIO(content))
        _document_text_cache[cache_key] = {
            "title": title,
            "download_href": href,
            "text": result.value,
            "mammoth_messages": [
                {"type": message.type, "message": message.message}
                for message in result.messages
            ],
        }

    cached = dict(_document_text_cache[cache_key])
    text = cached.get("text", "")
    cached["text"] = text[:max_chars]
    cached["truncated"] = len(text) > max_chars
    cached["original_characters"] = len(text)
    return cached


@mcp.tool()
async def search_draft_bills(
    title: str = "",
    proceeding_status: str = "IN_PROCESS",
    page: int = 0,
    size: int = 10,
    lang: str = "et",
) -> str:
    """Search Riigikogu draft bills.

    Use proceeding_status="IN_PROCESS" for bills currently under deliberation.
    Use title to search by title text. Returns a compact list with source URL.
    """
    params = {
        "lang": lang,
        "page": page,
        "size": min(max(size, 1), 50),
        "title": title or None,
        "proceedingStatus": proceeding_status or None,
    }
    data = await _get_json("/api/volumes/drafts", params)
    rows = _page_items(data)
    return _to_json(
        {
            "source": _source_url("/api/volumes/drafts", params),
            "page": _page_metadata(data),
            "bills": [_summarize_bill(row) for row in rows],
        }
    )


@mcp.tool()
async def get_draft_bill(
    uuid: str,
    lang: str = "et",
    include_raw: bool = False,
) -> str:
    """Get metadata and available documents for one Riigikogu draft bill."""
    details = await _bill_details(uuid, lang)
    texts = _get_texts(details)
    result: dict[str, Any] = {
        "source": _source_url(f"/api/volumes/drafts/{uuid}", {"lang": lang}),
        "uuid": _first_present(details, ["uuid", "id"]) or uuid,
        "number": _first_present(
            details,
            ["mark", "number", "volumeNumber", "draftNumber"],
        ),
        "title": _first_present(details, ["title", "name"]),
        "type": _first_present(details, ["draftTypeCode", "type", "volumeType"]),
        "proceeding_status": _first_present(
            details,
            ["proceedingStatus", "status", "proceedingStatusCode", "activeDraftStatus"],
        ),
        "active_stage": details.get("activeDraftStage"),
        "active_status": details.get("activeDraftStatus"),
        "initiated": details.get("initiated"),
        "introduction": _trim(details.get("introduction"), 2000),
        "explanatory_memo_summary": _trim(
            details.get("explanatoryMemoSummary"),
            2000,
        ),
        "documents": [_summarize_document(document) for document in texts],
        "available_fields": sorted(details.keys()),
    }
    if include_raw:
        result["raw"] = details
    return _to_json(result)


@mcp.tool()
async def get_bill_analysis_context(
    uuid: str,
    lang: str = "et",
    max_chars_per_document: int = 30000,
) -> str:
    """Fetch bill text and memo text, then assemble context for AI legal review.

    The returned context mirrors Apsakaleidja's structure: introduction, bill
    text, explanatory memorandum as context only, and memorandum summary.
    """
    max_chars = min(max(max_chars_per_document, 1000), 60000)
    details = await _bill_details(uuid, lang)
    texts = _get_texts(details)
    bill_document = _select_document(texts, "eelnõu")
    memo_document = _select_document(texts, "seletuskiri")

    warnings: list[str] = []
    bill_text = ""
    memo_text = ""
    bill_download: dict[str, Any] | None = None
    memo_download: dict[str, Any] | None = None

    if bill_document:
        bill_download = await _download_docx_text(bill_document, max_chars)
        bill_text = bill_download.get("text", "")
        if bill_download.get("warning"):
            warnings.append(str(bill_download["warning"]))
    else:
        warnings.append("No document with 'eelnõu' in the title was found.")

    if memo_document:
        memo_download = await _download_docx_text(memo_document, max_chars)
        memo_text = memo_download.get("text", "")
        if memo_download.get("warning"):
            warnings.append(str(memo_download["warning"]))
    else:
        warnings.append("No document with 'seletuskiri' in the title was found.")

    introduction = details.get("introduction") or ""
    summary = details.get("explanatoryMemoSummary") or ""
    context = (
        "SISSEJUHATUS:\n"
        f"{introduction}\n\n"
        "EELNÕU TEKST:\n"
        f"{bill_text}\n\n"
        "SELETUSKIRI (ainult kontekstiks):\n"
        f"{memo_text}\n\n"
        "SELETUSKIRJA KOKKUVÕTE:\n"
        f"{summary}"
    )

    return _to_json(
        {
            "source": _source_url(f"/api/volumes/drafts/{uuid}", {"lang": lang}),
            "uuid": uuid,
            "title": _first_present(details, ["title", "name"]),
            "selected_documents": {
                "bill_text": _summarize_document(bill_document) if bill_document else None,
                "explanatory_memo": (
                    _summarize_document(memo_document) if memo_document else None
                ),
            },
            "download_results": {
                "bill_text": bill_download,
                "explanatory_memo": memo_download,
            },
            "warnings": warnings,
            "analysis_context": context,
        }
    )


@mcp.tool()
async def explain_legislative_review_rubric() -> str:
    """Explain the issue categories and risk levels for draft-bill review."""
    return """
Use this rubric to review the normative text of a Riigikogu draft bill.
The explanatory memorandum is context only. Do not critique political goals.

Severity levels:
- HIGH: Alters legal meaning, creates a legal loophole, causes financial loss,
  deprives rights, or prevents implementation.
- MEDIUM: May create court disputes, enforcement ambiguity, or interpretation
  problems.
- LOW: Technical or stylistic deficiency that does not affect legal substance.

Issue types:
- logic: Internal contradictions, impossible conditions, circular definitions.
- reference: Broken or ambiguous references to paragraphs, laws, or provisions.
- terminology: Inconsistent terms for the same concept or missing qualifiers.
- coherence: Parallel provisions differ in ways that alter coverage.
- date: Impossible or contradictory effective dates or transition gaps.
- calculation: Errors in formulas, thresholds, percentages, or numeric values.
- structure: Duplicate/missing numbering or broken hierarchy.
- completeness: Exhaustive lists that are incomplete, conditions without
  consequences, exceptions without base rules.
- ambiguity: Unclear pronouns or ambiguous conjunction scope.
- other: Anything not covered above.

Systematic method:
1. Identify parallel provisions.
2. Compare wording where provisions should match.
3. Trace every reference chain to its endpoint.
4. Check numerical coherence.
5. Verify structure, numbering, and hierarchy.
"""


if __name__ == "__main__":
    mcp.run()
