"""Answerer node (#46). Owner: Beste. See prompts/answerer_system.md.

Code chooses the products and builds `comparison_table` and `citations` from the retrieved evidence, so every
citation points at a real `doc_id` or `url`. The LLM only writes `final_answer` and `spoken_summary` from that
evidence. With the fake provider, with no matching products, or if the LLM call fails, a fixed template is used.


On a revision the node reads `critic`: products named in the Critic's issues are dropped and the feedback is
passed to the LLM.
"""

from __future__ import annotations

from agent.signals import about_earlier_picks, node_details, wants_live
import json
import re
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from agent.llm import invoke_structured
from agent.nodes.reconcile import short_title
from agent.prompts import prompt_section, system_prompt_for
from config.graph import SPOKEN_SUMMARY_MAX_WORDS, TOP_N_ANSWER, WEB_SOURCES_IN_ANSWER
from config.llm import get_llm_settings
from contracts.state import MAX_CRITIC_REVISIONS, AgentState, Citation, ComparisonRow, log_step

WARNING_NOTE = "Check the age grade and warnings on the package."
SPOKEN_WARNING = "Please check the package warnings."
AGE_NOT_LISTED = "age range not listed"
AGE_NOTE = "Some of these listings don't state an age range."
SMALL_PARTS_WORDS = ("small part", "choking")
# Price labels, the same wording as the Reconcile notes: "catalog price (2020)" and "current price at <store>".
CATALOG_LABEL = "catalog price (2020)"
PRICE_NOTE = "These are 2020 catalog prices. Want me to check current ones?"
PRICE_NOTE_NO_LIVE = "I couldn't find a current price for the ones marked catalog price (2020)."
SPOKEN_PRICE_NOTE = "Prices are from our 2020 catalog."
MARKER_RE = re.compile(r"\[\d+\]")
NO_MATCH_ANSWER = ("I couldn't find a {category} in our catalog that fits your request. Want me to look for something "
                   "similar, or check current listings online?")
NO_MATCH_SPOKEN = "I couldn't find a {category} that fits in our catalog. Want me to look for something similar?"


class AnswerDraft(BaseModel):
    """LLM output for the Answerer."""

    other_requests_reply: str | None = Field(None, description=(
        "Only if the input lists other_requests: one sentence that names what you won't do (each item, in plain "
        "words) and, when there is one, what the user can do instead with what this answer gives them (the products and "
        "links shown) or a route the guardrails name. Don't invent other people, places, or services. Not a refusal "
        "of the whole message (you are answering it), so never a guardrails template."))
    answer: str = Field(..., description="On-screen answer with the given [n] citation markers after each fact.")
    # Optional: models sometimes omit it (v1b T22). The code then builds it, instead of discarding the answer.
    spoken_summary: str = Field("", description="At most 35 words, no citation markers, for text-to-speech.")
    no_match: bool = Field(False, description="True only if none of the products is the kind of product the user "
                                              "asked for.")


# ---------------------------------------------------------------- helpers

def age_range(p: dict) -> str | None:
    lo, hi = p.get("min_age_years"), p.get("max_age_years")
    if lo is None and hi is None:
        return None
    fmt = lambda x: f"{x:g}"  # noqa: E731
    if hi is None or hi >= 99:
        return f"{fmt(lo)}+ years" if lo is not None else None
    return f"{fmt(lo or 0)}-{fmt(hi)} years"


def limit_words(text: str, n: int) -> str:
    """At most n words, cut at a sentence end when at least one whole sentence fits (spoken text stays natural)."""
    words = text.split()
    if len(words) <= n:
        return text
    kept, count = [], 0
    for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
        size = len(sentence.split())
        if count + size > n:
            break
        kept.append(sentence)
        count += size
    return " ".join(kept) if kept else " ".join(words[:n]).rstrip(",.;:") + "."


def price_label(row: ComparisonRow) -> str:
    """'$12.15 catalog price (2020)', '$14.97 current price at walmart.com', or 'price not listed'."""
    if row.get("price") is None:
        return "price not listed"
    if row.get("price_source") == "web":
        store = urlsplit(row.get("live_url") or "").netloc.removeprefix("www.") or "the store"
        return f"${row['price']:.2f} current price at {store}"
    return f"${row['price']:.2f} {CATALOG_LABEL}"


def price_note(state: AgentState, rows: list[ComparisonRow]) -> str | None:
    """Closing line when any shown price comes from the 2020 catalog."""
    if not any(r.get("price") is not None and r.get("price_source") == "catalog" for r in rows):
        return None
    return PRICE_NOTE_NO_LIVE if wants_live(state) else PRICE_NOTE


def end_with(answer: str, closing: str) -> str:
    """Append the code's closing line. If that line asks a question, a closing question the model wrote on the
    answer's last line is dropped, so the answer ends with one question, not two."""
    lines = answer.rstrip().split("\n")
    code_notes = {AGE_NOTE, WARNING_NOTE}
    last = len(lines) - 1
    while last > 0 and lines[last].strip() in code_notes:  # notes the code appended before this line
        last -= 1
    model_question = last > 0 and lines[last].strip().endswith("?") and not MARKER_RE.search(lines[last])
    if model_question and closing.rstrip().endswith("?"):
        del lines[last]  # one closing question: the code's
    elif model_question:
        lines.insert(last, closing)  # a statement goes before the model's closing question, which stays last
        return "\n".join(lines).rstrip()
    return "\n".join(lines).rstrip() + "\n" + closing


def _says_catalog_price(text: str, rows) -> bool:
    """True if the spoken text names a price that is shown as a 2020 catalog price (not a live one)."""
    said = {round(float(x), 2) for x in re.findall(r"\$(\d+(?:\.\d{1,2})?)", text)}
    return any(r.get("price_source") == "catalog" and r.get("price") is not None and round(r["price"], 2) in said
               for r in rows)


def clean_spoken(text: str, needs_warning: bool, catalog_prices: bool = False, rows=None) -> str:
    text = " ".join(MARKER_RE.sub("", text).split())
    text = re.sub(r"\s+([.,!?])", r"\1", text)  # "$5.99 [1]." left "$5.99 ."
    if rows is not None:  # only when the price it reads out is a catalog one: "$26.99 at Walmart right now" isn't
        catalog_prices = _says_catalog_price(text, rows)
    if catalog_prices and "$" in text and "2020" not in text:
        budget = SPOKEN_SUMMARY_MAX_WORDS - len(SPOKEN_PRICE_NOTE.split()) - \
            (len(SPOKEN_WARNING.split()) if needs_warning and "warning" not in text.lower() else 0)
        text = limit_words(text, budget) + " " + SPOKEN_PRICE_NOTE
    if needs_warning and "warning" not in text.lower():
        budget = SPOKEN_SUMMARY_MAX_WORDS - len(SPOKEN_WARNING.split())
        return limit_words(text, budget) + " " + SPOKEN_WARNING
    return limit_words(text, SPOKEN_SUMMARY_MAX_WORDS)


def _mentions(text: str | None, words) -> bool:
    low = (text or "").lower()
    return any(w in low for w in words)


def flagged_doc_ids(critic: dict, known_ids) -> set[str]:
    """doc_ids named in the Critic's issues (the Answerer drops them on a revision)."""
    # Only constraint and safety problems remove a product; wording problems are fixed by rewriting.
    issues = " ".join((critic.get("constraint_violations") or []) + (critic.get("safety_issues") or []))
    return {d for d in known_ids if d in issues}


# ---------------------------------------------------------------- product choice

def select_products(state: AgentState) -> tuple[list[tuple[dict, dict]], list[str], list[str]]:
    """(picks as (reconciled, rag product), user-facing reasons for left-out products, doc_ids dropped on critic's request)."""
    c = state.get("constraints") or {}
    budget, age = c.get("budget_max"), c.get("child_age_years")
    min_rating = c.get("min_rating")
    excluded = [e.lower() for e in c.get("exclude_features") or []]
    rag_by_id = {p["doc_id"]: p for p in state.get("rag_results") or []}
    reconciled = state.get("reconciled") or []
    flagged = flagged_doc_ids(state.get("critic") or {}, [r["doc_id"] for r in reconciled])

    # With a child's age given, a product with no age grade is left out for a child under 3 (small-parts risk).
    # For an older child it keeps its relevance rank and is marked "age range not listed": moving it to the end
    # let unrelated age-graded products push the one real match out of the top 3.
    picks, left_out, dropped, unknown_names = [], [], [], []
    for r in reconciled:
        p = rag_by_id.get(r["doc_id"], {})
        name = short_title(r["title"], 6)
        warnings = " ".join(p.get("safety_warnings") or [])
        price, min_age = r.get("chosen_price"), p.get("min_age_years")
        if r["doc_id"] in flagged:
            dropped.append(r["doc_id"])
            continue
        if budget is not None and price is not None and price > budget:
            left_out.append(f"{name} is ${price:.2f}, over your ${budget:g} budget")
        elif age is not None and min_age is not None and min_age > age:
            left_out.append(f"{name} is for ages {min_age:g}+")
        elif age is not None and p.get("max_age_years") is not None and 0 < p["max_age_years"] < age:
            left_out.append(f"{name} is for ages up to {p['max_age_years']:g}")
        elif age is not None and age < 3 and min_age is None:
            unknown_names.append(name)
        elif age is not None and age < 3 and _mentions(warnings, SMALL_PARTS_WORDS):
            left_out.append(f"{name} has a small-parts warning")
        elif excluded and (feat := next((e for e in excluded
                                         if _mentions(warnings + " " + (p.get("features_snippet") or ""), [e])), None)):
            left_out.append(f"{name} lists {feat}")
        elif min_rating is not None and p.get("rating") is not None and p["rating"] < min_rating:
            left_out.append(f"{name} is rated {p['rating']:g}, below {min_rating:g}")
        else:
            picks.append((r, p))
    if len(unknown_names) == 1:
        left_out.append(f"{unknown_names[0]} doesn't list an age range")
    elif unknown_names:
        left_out.append(f"{len(unknown_names)} matches don't list an age range, so I can't confirm they suit a child under 3")
    if not about_earlier_picks(state):  # products the user already saw keep the order they were shown in
        in_stock_first = lambda rp: rp[0].get("availability") == "out_of_stock"  # noqa: E731  stable sort
        picks = sorted(picks, key=in_stock_first)
    return picks[:TOP_N_ANSWER], left_out, dropped


def build_table(picks: list[tuple[dict, dict]]) -> tuple[list[ComparisonRow], list[Citation]]:
    citations: list[Citation] = []
    rows: list[ComparisonRow] = []
    for rank, (r, p) in enumerate(picks, start=1):
        markers = []
        citations.append({"marker": f"[{len(citations) + 1}]", "source_type": "private", "doc_id": r["doc_id"],
                          "url": None, "title": r["title"]})
        markers.append(citations[-1]["marker"])
        if r.get("live_url"):
            citations.append({"marker": f"[{len(citations) + 1}]", "source_type": "web", "doc_id": None,
                              "url": r["live_url"], "title": f"Live listing: {short_title(r['title'], 6)}"})
            markers.append(citations[-1]["marker"])
        rows.append({"rank": rank, "title": r["title"], "brand": r.get("brand"), "price": r.get("chosen_price"),
                     "price_source": r.get("price_source") or "unknown", "rating": p.get("rating"),
                     "age_range": age_range(p), "safety_warnings": p.get("safety_warnings"),
                     "doc_id": r["doc_id"], "live_url": r.get("live_url"), "citation_markers": markers})
    return rows, citations


def needs_warning_note(state: AgentState, picks: list[tuple[dict, dict]]) -> bool:
    age = (state.get("constraints") or {}).get("child_age_years")
    return bool(picks) and ((age is not None and age < 3) or any(p.get("safety_warnings") for _, p in picks)
                            or (age is not None and any(p.get("min_age_years") is None for _, p in picks)))


def needs_age_note(state: AgentState, picks: list[tuple[dict, dict]]) -> bool:
    """A child's age was given and a shown product has no age grade."""
    age = (state.get("constraints") or {}).get("child_age_years")
    return age is not None and any(p.get("min_age_years") is None for _, p in picks)


# ---------------------------------------------------------------- text

def template_answer(picks, rows, left_out, child_age=None) -> tuple[str, str]:
    """Deterministic answer (fake provider, no products, or LLM failure)."""
    if not picks:
        first = "I couldn't find a product in our catalog that matches all of your requirements."
        if child_age is not None:
            question = f" Want me to look for toys made for a {child_age:g}-year-old instead?"
        else:
            question = " Want me to try a different budget or type of toy?"
        answer = first + (" " + "; ".join(left_out) + "." if left_out else "") + question
        return answer, first + " Details are on screen." + question

    lines = []
    for row, (r, p) in zip(rows, picks):
        # Short name and plain words: the reconcile notes are evidence for the LLM, not text for the user.
        bits = [price_label(row)]
        if row.get("price_source") == "web" and r.get("catalog_price") is not None \
                and round(r["catalog_price"], 2) != round(row["price"] or 0, 2):
            bits.append(f"was ${r['catalog_price']:.2f} in our 2020 catalog")
        if r.get("availability") == "out_of_stock" and r.get("live_url"):
            bits.append(f"out of stock at {urlsplit(r['live_url']).netloc.removeprefix('www.')}")
        if p.get("rating") is not None:
            bits.append(f"{p['rating']} stars")
        if row["age_range"]:
            bits.append(f"ages {row['age_range']}")
        elif child_age is not None:
            bits.append(AGE_NOT_LISTED)
        line = f"{row['rank']}. {product_name(r['title'])}: " + ", ".join(bits) + " " + "".join(row["citation_markers"])
        if p.get("safety_warnings"):
            line += f". Listing warnings: {'; '.join(p['safety_warnings'])}"
        lines.append(line)
    n = len(picks)
    answer = f"Here {'are' if n > 1 else 'is'} {n} option{'s' if n > 1 else ''} for you:\n" + "\n".join(lines)
    if left_out:
        answer += "\nLeft out: " + "; ".join(left_out) + "."

    top = picks[0][0]
    spoken = f"My top pick is {product_name(top['title'])}"
    if top.get("chosen_price") is not None:
        spoken += f" at ${top['chosen_price']:.2f}"
        spoken += " in our 2020 catalog" if top.get("price_source") == "catalog" else ""
    spoken += "."
    if top.get("price_conflict") and top.get("price_source") == "web":
        spoken += f" That's up from ${top['catalog_price']:.2f} in 2020." if top["live_price"] > top["catalog_price"] \
            else f" That's down from ${top['catalog_price']:.2f} in 2020."
    if n > 1:
        spoken += f" I also found {n - 1} more option{'s' if n > 2 else ''}."
    spoken += " Details and sources are on screen."
    return answer, spoken


def product_name(title: str) -> str:
    """A short name for the answer: the head of the listing title, plus its next part when the head is only a
    brand ('Osmo - Hot Wheels MindRacers Game - Ages 7+ ...' -> 'Osmo Hot Wheels MindRacers Game')."""
    head = short_title(title)
    parts = [p.strip() for p in title.split(" - ")]
    if len(head.split()) <= 2 and len(parts) > 1 and parts[0] == head:
        return f"{head} {short_title(parts[1])}"
    return head


def evidence(picks, rows, web_results=None) -> list[dict]:
    """Only the chosen products' facts go to the LLM, plus the text of each product's matched live listing."""
    snippets = {w.get("url"): w.get("snippet") for w in web_results or []}
    out = []
    for row, (r, p) in zip(rows, picks):
        out.append({
            "rank": row["rank"], "doc_id": row["doc_id"], "citation_markers": row["citation_markers"],
            "name": product_name(r["title"]), "title": r["title"], "brand": r.get("brand"),
            "price": r.get("chosen_price"), "price_source": r.get("price_source"), "price_label": price_label(row),
            "catalog_price": r.get("catalog_price"), "live_price": r.get("live_price"),
            "availability": r.get("availability"), "rating": p.get("rating"),
            "age_range": row["age_range"] or "not listed", "safety_warnings": p.get("safety_warnings"),
            "features": p.get("features_snippet"), "note": r.get("note"),
            "live_snippet": snippets.get(r.get("live_url")) if r.get("live_url") else None,
        })
    return out


def web_sources(state: AgentState, citations: list[Citation]) -> tuple[list[Citation], list[dict]]:
    """Live results that match no catalog product, as extra citations numbered after the products' markers, and the
    evidence the LLMs read for them. Without these, web.search could never answer about a product the 2020 catalog
    lacks or a recall: Reconcile only attaches web results to catalog products."""
    taken = {c.get("url") for c in citations} | {r.get("live_url") for r in state.get("reconciled") or []}
    cits: list[Citation] = []
    ev: list[dict] = []
    for w in state.get("web_results") or []:
        if len(cits) >= WEB_SOURCES_IN_ANSWER:
            break
        if not w.get("url") or w["url"] in taken:
            continue
        taken.add(w["url"])
        marker = f"[{len(citations) + len(cits) + 1}]"
        cits.append({"marker": marker, "source_type": "web", "doc_id": None, "url": w["url"],
                     "title": w.get("title") or w.get("source_domain") or w["url"]})
        ev.append({"marker": marker, "title": w.get("title"), "site": w.get("source_domain"),
                   "snippet": w.get("snippet"), "price": w.get("price"), "availability": w.get("availability")})
    return cits, ev


def router_other_requests(state: AgentState) -> list[str]:
    """What the Router found the user asked for besides toys (logged in its step; not a state field)."""
    return list(node_details(state, "router").get("other_requests") or [])


def llm_answer(state: AgentState, picks, rows, left_out, web_ev=None) -> tuple[str, str, dict]:
    critic = state.get("critic") or {}
    revising = bool(state.get("revision_count")) and not critic.get("approved", True)
    payload = {
        "request": state.get("transcript", ""),
        "intent": state.get("intent"),
        "constraints": {k: v for k, v in (state.get("constraints") or {}).items() if v not in (None, []) and v is not False},
        "products": evidence(picks, rows, state.get("web_results")),
        "left_out": left_out,
    }
    if web_ev:
        payload["web_sources"] = web_ev
    other = router_other_requests(state)
    if other:
        payload["other_requests"] = other
    if revising:
        payload["critic_feedback"] = critic.get("feedback", "")
        payload["previous_answer"] = state.get("draft_answer", "")
    system = system_prompt_for("answerer_system", guardrails=prompt_section("guardrails"))
    draft, meta = invoke_structured("answerer", AnswerDraft, system, json.dumps(payload, ensure_ascii=False))
    reply = (draft.other_requests_reply or "").strip() if other else ""
    return draft.answer.strip(), draft.spoken_summary.strip(), {**meta, "no_match": draft.no_match,
                                                                 "other_requests": other,
                                                                 "other_requests_reply": reply or None}


FILLER_RE = re.compile(r"^.*\b(left out no|no products were left out|nothing was left out)\b.*$\n?", re.I | re.M)


def put_first(answer: str, sentence: str | None) -> str:
    """Open the answer with the model's sentence about other requests, unless the answer already contains it."""
    def norm(t):
        return " ".join(re.findall(r"[a-z0-9]+", (t or "").lower()))
    if not sentence or norm(sentence) in norm(answer):
        return answer
    return f"{sentence}\n{answer}"


def renumber(answer: str, citations: list[Citation], rows: list[ComparisonRow] | None = None):
    """Number the shown citations [1], [2], ... in order, and rewrite the answer's (and the table rows') markers to
    match, so dropping a product never leaves a gap like [1], [3]. Returns (answer, citations) or, with rows,
    (answer, citations, rows)."""
    mapping = {c["marker"]: f"[{i}]" for i, c in enumerate(citations, start=1)}
    answer = MARKER_RE.sub(lambda m: mapping.get(m.group(0), m.group(0)), answer)
    citations = [{**c, "marker": mapping[c["marker"]]} for c in citations]
    if rows is None:
        return answer, citations
    rows = [{**r, "citation_markers": [mapping.get(m, m) for m in r["citation_markers"]]} for r in rows]
    return answer, citations, rows


def plain_text(answer: str) -> str:
    """Remove markdown emphasis and heading marks: the answer is shown and read as plain text."""
    answer = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: m.group(1) or m.group(2), answer)
    return re.sub(r"^#{1,6}\s+", "", answer, flags=re.M)


def drop_filler(answer: str, left_out: list[str]) -> str:
    """Remove a 'left out nothing' line the model sometimes adds when nothing was left out."""
    return answer if left_out else FILLER_RE.sub("", answer).strip()


_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n+")
# A sentence that says a product was NOT picked must not get its markers ("I left out the Green Toys
# Submarine..." was cited once, so the left-out product stayed in the table).
LEFT_OUT_RE = re.compile(r"\b(left out|leaving out|didn't include|did not include|excluded|skipped|isn't a|is not a)\b",
                         re.I)
_TRAILING_MARKERS = re.compile(r"(?:\s*\[\d+\]){2,}\s*$")


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def _title_keys(rows: list[ComparisonRow]) -> list[list[str]]:
    """Each row's name key, without the leading words every shown title shares.

    "Melissa & Doug Sunny Patch Giddy Buggy" and "Melissa & Doug Sunny Patch Spark Shark" both start with
    "melissa doug sunny", so first-three-word keys can't tell them apart and one product's markers land on the
    other's line. Dropping the shared start gives "giddy buggy bug" and "spark shark toss"."""
    heads = [_words(short_title(r["title"], 10)) for r in rows]
    shared = 0
    if len(heads) > 1:
        while all(len(h) > shared + 1 for h in heads) and len({h[shared] for h in heads}) == 1:
            shared += 1
    return [h[shared:shared + 3] or h[:3] for h in heads]


def _names(words: list[str], key: list[str], mismatches: int) -> bool:
    """True if `key` appears as consecutive words, allowing up to `mismatches` differing words."""
    n = len(key)
    return any(sum(w != k for w, k in zip(words[j:j + n], key)) <= mismatches for j in range(len(words) - n + 1))


def _own_line_markers(answer: str, trailing: re.Match, rows: list[ComparisonRow]) -> bool:
    """True if a marker run at the end belongs to one product and sits on a line that has text before it."""
    line = answer[: trailing.start()].rsplit("\n", 1)[-1].strip()
    found = set(MARKER_RE.findall(trailing.group()))
    return bool(line) and any(found <= set(r["citation_markers"]) for r in rows)


def place_markers(answer: str, rows: list[ComparisonRow]) -> tuple[str, int]:
    """Put each product's markers after the first sentence that names it; drop a marker cluster left at the end.

    The LLM sometimes writes correct facts but cites them all at the end ("...[1][2][3][4][5]") or not at all,
    which breaks per-fact citation. Returns (answer, number of products whose markers were placed by code).
    """
    trailing = _TRAILING_MARKERS.search(answer)
    if trailing and _own_line_markers(answer, trailing, rows):
        trailing = None  # the last product's own markers, e.g. "... 20 pieces. [4][5]", not a cluster
    body_before = answer[: trailing.start()] if trailing else answer
    pieces = _SENTENCE_END.split(answer)
    seps = _SENTENCE_END.findall(answer)
    placed = 0
    # Longest keys first, and a sentence already holding another product's markers is the last choice: "LEGO
    # Classic" must not take the sentence about "LEGO Classic Bricks Box", and two identical titles take two lines.
    order = sorted(zip(rows, _title_keys(rows)), key=lambda rk: -len(rk[1]))
    for row, key in order:
        if not key or any(m in body_before for m in row["citation_markers"]):
            continue  # already cited in the text (outside an end-of-answer cluster)
        # Exact title words first; then, on lines with no marker yet, allow one differing word
        # (the LLM fixes catalog typos, e.g. "Small Wold Toys" -> "Small World Toys").
        named = [i for i, piece in enumerate(pieces) if not LEFT_OUT_RE.search(piece) and _names(_words(piece), key, 0)]
        hit = next((i for i in named if not MARKER_RE.search(pieces[i])), named[0] if named else None)
        if hit is None and row.get("price") is not None:  # the line quoting this product's own price label
            label = price_label(row).lower()
            hit = next((i for i, piece in enumerate(pieces) if label in piece.lower()
                        and not LEFT_OUT_RE.search(piece) and not MARKER_RE.search(piece)), None)
        if hit is None and len(key) == 3:
            hit = next((i for i, piece in enumerate(pieces) if not MARKER_RE.search(piece)
                        and not LEFT_OUT_RE.search(piece) and _names(_words(piece), key, 1)), None)
        if hit is not None and not any(m in pieces[hit] for m in row["citation_markers"]):
            pieces[hit] = pieces[hit].rstrip() + " " + "".join(row["citation_markers"])
            placed += 1
    text = "".join(p + (seps[i] if i < len(seps) else "") for i, p in enumerate(pieces))
    trailing = _TRAILING_MARKERS.search(text)
    if placed and trailing:
        body = text[: trailing.start()]
        if all(m in body for m in MARKER_RE.findall(trailing.group())):  # every marker is now cited in place
            text = body.rstrip()
    return text, placed


def keep_cited(answer: str, picks, rows, citations):
    """Keep only the products the LLM's answer actually cites, so the table matches the text.

    If the answer cites nothing, everything is kept and the Critic reports the missing markers.
    """
    used = set(MARKER_RE.findall(answer))
    keep = [i for i, row in enumerate(rows) if used & set(row["citation_markers"])]
    if not keep or len(keep) == len(rows):
        return picks, rows, citations
    picks = [picks[i] for i in keep]
    rows = [{**rows[i], "rank": n} for n, i in enumerate(keep, start=1)]
    markers = {m for row in rows for m in row["citation_markers"]}
    return picks, rows, [c for c in citations if c["marker"] in markers]


# ---------------------------------------------------------------- node

def finish_answer(state: AgentState, picks, rows, answer: str, spoken: str, warn: bool,
                  reply: str | None = None) -> tuple[str, str]:
    """The code's part of every answer: age and warning notes, the other-requests reply first, the price line last,
    and a clean spoken summary."""
    if needs_age_note(state, picks) and "age range" not in answer.lower():
        answer += "\n" + AGE_NOTE
    if warn and WARNING_NOTE.lower() not in answer.lower():
        answer += "\n" + WARNING_NOTE
    answer = put_first(answer, reply)
    note = price_note(state, rows)
    if note and note.lower() not in answer.lower():
        answer = end_with(answer, note)
    return answer, clean_spoken(spoken, warn, rows=rows)


def judged_no_catalog_match(state: AgentState) -> bool:
    """True if any Answerer draft this turn found that no catalog product is what was asked for ("no match", or an
    answer from live web sources only)."""
    return any((e.get("details") or {}).get("no_match")
               or str((e.get("details") or {}).get("source", "")).startswith(("llm (web sources only)", "no match"))
               for e in state.get("step_log") or [] if e.get("node") == "answerer")


def template_fallback(state: AgentState) -> dict:
    """The answer to show when the Critic rejected every draft: the cited template, built from the products the
    Critic did not flag. It states only facts copied from the evidence, so nothing the Critic rejected ships."""
    runs = [e.get("details") or {} for e in state.get("step_log") or [] if e.get("node") == "answerer"]
    last = runs[-1] if runs else {}
    reply = last.get("other_requests_reply")
    # If any draft this turn judged that no catalog product is what was asked for, showing catalog products now
    # would answer a different question: say nothing matched.
    if judged_no_catalog_match(state):
        category = (state.get("constraints") or {}).get("category") or "product like that"
        answer = put_first(NO_MATCH_ANSWER.format(category=category), reply)
        return {"draft_answer": answer, "final_answer": answer, "spoken_summary": NO_MATCH_SPOKEN.format(category=category),
                "comparison_table": [], "citations": []}
    picks, left_out, _ = select_products(state)
    dropped = {d for r in runs for d in r.get("dropped") or []}  # flagged by the Critic in any round, not just the last
    picks = [(r, p) for r, p in picks if r["doc_id"] not in dropped]
    if state.get("intent") == "product_question" and not about_earlier_picks(state):
        picks = picks[:1]  # a question about one product shows that product, but not when it is about earlier picks
    rows, citations = build_table(picks)
    child_age = (state.get("constraints") or {}).get("child_age_years")
    answer, spoken = template_answer(picks, rows, left_out, child_age)
    answer, spoken = finish_answer(state, picks, rows, answer, spoken, needs_warning_note(state, picks), reply)
    return {"draft_answer": answer, "final_answer": answer, "spoken_summary": spoken,
            "comparison_table": rows, "citations": citations}


def answerer_node(state: AgentState) -> dict:
    picks, left_out, dropped = select_products(state)
    rows, citations = build_table(picks)
    warn = needs_warning_note(state, picks)
    revision = state.get("revision_count", 0)

    source, meta, errors = "template", {}, []
    child_age = (state.get("constraints") or {}).get("child_age_years")
    answer, spoken = template_answer(picks, rows, left_out, child_age)
    web_cits, web_ev = web_sources(state, citations)
    if (picks or web_ev) and get_llm_settings("answerer").provider != "fake":
        try:
            llm_text, llm_spoken, meta = llm_answer(state, picks, rows, left_out, web_ev)
            llm_text, placed = place_markers(llm_text, rows)
            used = set(MARKER_RE.findall(llm_text))
            cited_web = [c for c in web_cits if c["marker"] in used]
            cites_products = any(used & set(r["citation_markers"]) for r in rows)
            if cited_web and (meta.get("no_match") or not cites_products):
                # No catalog product fits, but a live source answers the question (a recall notice, a product the
                # 2020 catalog lacks): show that, cited to its URL, with no catalog table.
                answer, spoken, source = drop_filler(llm_text, left_out), llm_spoken.strip(), "llm (web sources only)"
                answer, cited_web = renumber(plain_text(answer), cited_web)
                picks, rows, citations, warn = [], [], cited_web, False
                if not spoken:
                    spoken = limit_words(MARKER_RE.sub("", answer), SPOKEN_SUMMARY_MAX_WORDS)
            elif meta.get("no_match"):  # nothing retrieved is the kind of product asked for; the Critic checks this
                category = (state.get("constraints") or {}).get("category") or "product like that"
                answer, spoken = NO_MATCH_ANSWER.format(category=category), NO_MATCH_SPOKEN.format(category=category)
                picks, rows, citations, source = [], [], [], "no match (LLM; reviewed by the Critic)"
                warn = False
            elif MARKER_RE.search(llm_text):
                answer, source = plain_text(drop_filler(llm_text, left_out)), "llm"
                spoken = llm_spoken.strip() or spoken  # template spoken summary if the model left it out
                if placed:
                    source += f" (code placed markers for {placed} product{'s' if placed > 1 else ''})"
                if not llm_spoken.strip():
                    source += " (spoken summary from template)"
                picks, rows, citations = keep_cited(answer, picks, rows, citations)
                answer, citations, rows = renumber(answer, citations + cited_web, rows)
                warn = needs_warning_note(state, picks)
                if not llm_spoken.strip():  # rebuild it for the products actually shown
                    spoken = template_answer(picks, rows, left_out, child_age)[1]
            elif revision < MAX_CRITIC_REVISIONS:
                # Uncited, with rewrites left: keep the draft so the Critic's citation check sends it back ("cite each
                # fact") instead of silently showing the catalog template, which may answer a different question.
                answer, source = plain_text(llm_text), "llm (no citation markers; sent back for them)"
                spoken = llm_spoken.strip() or spoken
            elif judged_no_catalog_match(state):
                # Uncited, and an earlier draft this turn found no catalog product fits: the catalog template would
                # answer a different question, so say nothing matched.
                category = (state.get("constraints") or {}).get("category") or "product like that"
                answer, spoken = NO_MATCH_ANSWER.format(category=category), NO_MATCH_SPOKEN.format(category=category)
                picks, rows, citations, warn = [], [], [], False
                source = "no match (LLM answer had no citation markers; an earlier draft found no catalog match)"
            else:  # an uncited answer is never shown; the template is fully cited
                source = "template (LLM answer had no citation markers)"
        except Exception as e:  # noqa: BLE001
            errors.append(f"answerer: LLM call failed, used template: {e}")
            meta = {"error": str(e)}

    answer, spoken = finish_answer(state, picks, rows, answer, spoken, warn, meta.get("other_requests_reply"))

    summary = f"{len(rows)} products, {len(citations)} citations ({source})"
    if revision:
        summary += f", revision {revision}"
    if dropped:
        summary += f", dropped on critic's request: {', '.join(dropped)}"
    out = {"draft_answer": answer, "final_answer": answer, "comparison_table": rows, "citations": citations,
           "spoken_summary": spoken,
           **log_step("answerer", summary, doc_ids=[r["doc_id"] for r in rows], left_out=left_out,
                      dropped=dropped, source=source, web_sources=web_ev, **meta)}
    if errors:
        out["errors"] = errors
    return out
