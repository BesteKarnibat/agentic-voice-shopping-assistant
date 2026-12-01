"""Retriever node (#44): run the plan through MCP. No LLM; policy in prompts/retriever_tools.md."""

from __future__ import annotations

import asyncio
import time

from pydantic import ValidationError

from agent.history import recommended_products
from agent.mcp_client import ToolError, get_mcp_client
from agent.nodes.reconcile import short_title
from agent.signals import planner_detail
from config import graph as cfg
from contracts.state import AgentState, log_step
from contracts.tool_schemas import RagSearchInput, RagSearchOutput, WebSearchInput, WebSearchOutput


def _lookup_query(product: dict, about: str = "price") -> str:
    """'<brand> <short title> <about>'. Catalog titles are long marketing strings, so keep the head.

    `about` is "price" for current price/stock, or the product fact the Planner wants checked.
    """
    brand = product.get("brand") or ""
    title = short_title(product["title"])
    prefix = "" if not brand or title.lower().startswith(brand.lower()) else brand + " "
    return f"{prefix}{title} {about}"


def _same_product(title: str, wanted: str) -> bool:
    a, b = " ".join(title.lower().split()), " ".join(wanted.lower().split())
    return a == b or a.startswith(b) or b.startswith(a)


async def retriever_node(state: AgentState) -> dict:
    plan = state.get("plan") or {}
    calls: list[dict] = []
    errors: list[str] = []
    rag_results: list[dict] = []
    web_results: list[dict] = []
    fallback_reason = None

    try:
        client = await get_mcp_client()
    except Exception as e:  # noqa: BLE001
        msg = f"retriever: MCP server unavailable: {e}"
        return {"rag_results": [], "web_results": [], "errors": [msg],
                **log_step("retriever", "MCP server unavailable, no results", error=str(e))}

    async def call(tool: str, args_model, out_model):
        args = args_model.model_dump(exclude_none=True)
        t0 = time.perf_counter()
        record = {"tool": tool, "args": args}
        try:
            out = out_model.model_validate(await client.call(tool, args))
            record.update(ok=True, n_results=len(out.results))
            return out
        except (ToolError, ValidationError) as e:
            record.update(ok=False, error=str(e)[:300])
            errors.append(f"retriever: {tool} failed: {str(e)[:200]}")
            return None
        finally:
            record["latency_ms"] = int((time.perf_counter() - t0) * 1000)
            calls.append(record)

    # Catalog first.
    if plan.get("use_rag", True):
        try:
            rag_in = RagSearchInput(query=plan.get("rag_query") or state.get("transcript", "toy"),
                                    top_k=plan.get("top_k", cfg.DEFAULT_TOP_K), **plan.get("rag_filters", {}))
        except ValidationError as e:
            errors.append(f"retriever: invalid rag.search arguments: {e}")
            rag_in = None
        refs = planner_detail(state, "referenced_products") or []
        ref_ids = planner_detail(state, "referenced_doc_ids") or [None] * len(refs)
        if rag_in is not None and refs:
            # A follow-up about earlier picks: find each one again by its exact title, keep the order.
            outs = await asyncio.gather(*[
                call(cfg.RAG_TOOL, rag_in.model_copy(update={"query": t, "top_k": 3}), RagSearchOutput) for t in refs])
            seen: set[str] = set()
            for wanted, wanted_id, out in zip(refs, ref_ids, outs):
                results = out.results if out else []
                # The doc_id shown earlier is exact; the title match is the fallback when the id isn't in the hits.
                hit = (next((p for p in results if wanted_id and p.doc_id == wanted_id), None)
                       or next((p for p in results if _same_product(p.title, wanted)), None))
                if hit and hit.doc_id not in seen:
                    seen.add(hit.doc_id)
                    rag_results.append(hit.model_dump())
        names = planner_detail(state, "compare_products") or []
        if rag_in is not None and not rag_results and len(names) > 1:
            # A comparison of named products: one search per product, so one name can't crowd out the other
            # ("Magna-Tiles and LEGO Duplo" as one query found only Duplo). Best hit per name, in the user's order.
            outs = await asyncio.gather(*[
                call(cfg.RAG_TOOL, rag_in.model_copy(update={"query": n, "top_k": 3}), RagSearchOutput) for n in names])
            for out in outs:
                hit = next((p for p in (out.results if out else []) if p.doc_id not in {r["doc_id"] for r in rag_results}),
                           None)
                if hit:
                    rag_results.append(hit.model_dump())
        if rag_in is not None and not rag_results:
            # "Something else": leave out what was already shown, and ask for that many more so the rest still fill.
            shown = ({i for _, i in recommended_products(state.get("transcript", "")) if i}
                     if planner_detail(state, "exclude_earlier") else set())
            query = rag_in.model_copy(update={"top_k": min(20, rag_in.top_k + len(shown))}) if shown else rag_in
            out = await call(cfg.RAG_TOOL, query, RagSearchOutput)
            if out is not None:
                rag_results = [p.model_dump() for p in out.results if p.doc_id not in shown][: rag_in.top_k]

    # One live lookup per top catalog product, so results can be reconciled.
    web_queries: list[str] = []
    if plan.get("use_web"):
        # The Planner's own query, as written: it names what the user asked about, which may not be in the
        # catalog at all ("Fisher-Price Rock 'n Play recall").
        web_queries = [plan.get("web_query") or ("" if rag_results else plan.get("rag_query", ""))]
        if rag_results:
            # Each catalog match by its own name: '<product> price' for current price/stock, '<product> <facts to
            # verify>' for a product fact the catalog may lack.
            reason = planner_detail(state, "web_reason")
            about = " ".join(planner_detail(state, "verify") or []) if reason == "product_info" else "price"
            # A question about one product looks up that product only (the top match); a follow-up looks up each
            # earlier pick it refers to.
            refs = planner_detail(state, "referenced_products") or []
            n = (max(1, len(refs)) if refs
                 else 1 if state.get("intent") == "product_question" else cfg.WEB_LOOKUPS_PER_RUN)
            if about.strip():
                web_queries += [_lookup_query(p, about) for p in rag_results[:n]]
    elif plan.get("use_rag", True) and not rag_results:
        # Catalog empty: fall back to the web.
        fallback_reason = "rag.search returned no products; falling back to web.search"
        web_queries = [plan.get("web_query") or plan.get("rag_query", "")]

    web_queries = [q for q in dict.fromkeys(web_queries) if q.strip()]
    outs = await asyncio.gather(*[
        call(cfg.WEB_TOOL, WebSearchInput(query=q, max_results=cfg.WEB_MAX_RESULTS), WebSearchOutput)
        for q in web_queries
    ])
    seen_urls: set[str] = set()
    for out in outs:
        for r in (out.results if out else []):
            if r.url not in seen_urls:
                seen_urls.add(r.url)
                web_results.append(r.model_dump(mode="json"))

    summary = f"rag.search → {len(rag_results)} products"
    if web_queries:
        summary += f"; web.search x{len(web_queries)} → {len(web_results)} live results"
    if fallback_reason:
        summary += " (fallback: catalog empty)"
    if errors:
        summary += f"; {len(errors)} tool error(s)"
    update = {"rag_results": rag_results, "web_results": web_results,
              **log_step("retriever", summary, tool_calls=calls, fallback_reason=fallback_reason,
                         doc_ids=[p["doc_id"] for p in rag_results], urls=[w["url"] for w in web_results])}
    if errors:
        update["errors"] = errors
    return update
