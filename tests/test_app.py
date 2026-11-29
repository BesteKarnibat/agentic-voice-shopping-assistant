from app import view
from app.pipeline import run_turn
from tts import make_tts_node


class FakeTTS:
    extension = "mp3"

    def __init__(self):
        self.spoken = []

    def stream(self, text):
        self.spoken.append(text)
        yield b"x"


def _row(rank, title, src="catalog"):
    return {"rank": rank, "title": title, "brand": None, "price": 9.5, "price_source": src, "rating": 4.5,
            "age_range": None, "safety_warnings": None, "doc_id": f"d{rank}", "live_url": None, "citation_markers": [f"[{rank}]"]}


def test_comparison_table_is_top3_in_agreed_columns():
    s = {"comparison_table": [_row(4, "D"), _row(2, "B", "web"), _row(1, "A"), _row(3, "C")]}
    rows = view.comparison_rows(s)
    assert [r["Product"] for r in rows] == ["A", "B", "C"]
    assert list(rows[0]) == ["Product", "Price", "Rating", "Age range", "Warnings", "Source", "Citation"]
    assert rows[0]["Price"] == "$9.50" and rows[0]["Age range"] == "not stated" and rows[0]["Warnings"] == "none stated"
    assert rows[1]["Source"] == "Live web" and rows[0]["Citation"] == "[1]"


def test_citation_helpers():
    s = {
        "comparison_table": [_row(1, "A")],
        "citations": [
            {"marker": "[1]", "source_type": "private", "doc_id": "d1", "url": None, "title": "A"},
            {"marker": "[2]", "source_type": "web", "doc_id": None, "url": "https://x.test/a", "title": "A live"}],
        "step_log": [{"timestamp": "2026-01-01T10:20:30+00:00", "node": "router", "summary": "s", "details": {}}],
    }
    private, web = view.split_citations(s)
    assert len(private) == 1 and len(web) == 1
    assert view.private_doc_ids(s) == ["d1"]
    assert view.live_links(s) == [{"url": "https://x.test/a", "title": "A live"}]
    assert view.step_rows(s)[0]["time"] == "10:20:30"


def test_reply_and_route_for_clarification_and_refusal():
    clar = {"intent": "unclear", "clarification_question": "How many players will there be?"}
    assert view.reply_text(clar) == "How many players will there be?"
    assert "Asked to clarify" in view.route_summary(clar)
    unsafe = {"intent": "unsafe", "final_answer": "I can't recommend that toy for a baby.",
              "safety": {"is_safe": False, "category": "child_safety", "reason": None}}
    assert view.reply_text(unsafe).startswith("I can't")
    assert "child_safety" in view.route_summary(unsafe)
    assert view.comparison_rows({}) == [] and view.reply_text({}) == ""


def test_without_agent_only_asr_runs(monkeypatch):
    import app.pipeline as p

    monkeypatch.setattr(p, "load_agent", lambda: None)
    state, mode = run_turn(text="hello")
    assert mode == "asr_only" and state["transcript"] == "hello"
    assert "final_answer" not in state and "tts_audio_path" not in state


def test_run_agent_called_with_transcript_then_tts(tmp_path):
    seen = []

    def run_agent(transcript, **kw):
        seen.append((transcript, kw["session_id"]))
        return {"transcript": "overwritten?", "final_answer": "Pick A [1].", "spoken_summary": "Pick A.",
                "step_log": [{"timestamp": "", "node": "router", "summary": "ok", "details": {}}]}

    tts = FakeTTS()
    state, mode = run_turn(text="board game under $30", agent=run_agent,
                           tts_node=make_tts_node(tts, str(tmp_path)))
    assert mode == "agent" and [t for t, _ in seen] == ["board game under $30"] and seen[0][1] == state["session_id"]
    assert state["transcript"] == "board game under $30"  # ASR transcript kept
    assert [e["node"] for e in state["step_log"]] == ["asr", "router", "tts"]
    assert tts.spoken == ["Pick A."] and state["tts_audio_path"].endswith(".mp3")


def test_clarification_is_spoken(tmp_path):
    tts = FakeTTS()
    state, _ = run_turn(text="I need a toy", agent=lambda t, **kw: {"clarification_question": "How old is the child?"},
                        tts_node=make_tts_node(tts, str(tmp_path)))
    assert tts.spoken == ["How old is the child?"] and state["tts_audio_path"]


def test_agent_exception_is_reported():
    def boom(t, **kw):
        raise RuntimeError("graph down")

    state, mode = run_turn(text="hi", agent=boom)
    assert mode == "agent" and any("graph down" in e for e in state["errors"])


def test_on_step_is_forwarded_to_agent():
    got = []

    def agent(t, **kw):
        kw["on_step"]({"node": "router", "summary": "ok"})
        return {"final_answer": "A", "spoken_summary": "A"}

    run_turn(text="hi", agent=agent, tts_node=lambda s: {}, on_step=got.append)
    assert got == [{"node": "router", "summary": "ok"}]


def _shopping(products, intent="product_search"):
    return {"intent": intent, "final_answer": "A", "spoken_summary": "A",
            "comparison_table": [{"title": t} for t in products]}


def test_history_is_composed_in_eval_format_and_limited_to_two_turns():
    from app.pipeline import compose_transcript

    assert compose_transcript("hi", []) == "hi"
    h = [{"user": "u1", "products": ["P0"], "question": None},
         {"user": "u2", "products": ["A", "B", "C"], "question": None},
         {"user": "u3", "products": [], "question": "How old is the child?"}]
    assert compose_transcript("Why these 3 picks?", h) == (
        "Earlier in this conversation:\n- User said: u2\n  You recommended: A; B; C\n"
        "- User said: u3\n  You asked: How old is the child?\nNew message: Why these 3 picks?")
    assert "Current" not in compose_transcript("x", h)


def test_follow_up_gets_previous_turn_and_history_is_trimmed():
    sent, history = [], []
    replies = iter([_shopping(["Toy A", "Toy B"]), _shopping(["Toy C"]), _shopping(["Toy D"])])

    def agent(t, **kw):
        sent.append(t)
        return next(replies)

    for msg in ("toy for a 5 year old", "why these?", "and cheaper?"):
        run_turn(text=msg, agent=agent, tts_node=lambda s: {}, history=history)
    assert sent[0] == "toy for a 5 year old"
    assert sent[1].endswith("You recommended: Toy A; Toy B\nNew message: why these?")
    assert "toy for a 5 year old" in sent[1] and "New message: and cheaper?" in sent[2]
    assert len(history) == 2 and history[0]["user"] == "why these?"


def test_refused_and_out_of_scope_turns_are_not_carried_forward():
    history = []
    for intent in ("unsafe", "out_of_scope", "unclear"):  # unclear without a question is dropped too
        run_turn(text="x", agent=lambda t, **kw: {"intent": intent, "final_answer": "No."},
                 tts_node=lambda s: {}, history=history)
    assert history == []


def test_clarifying_question_is_remembered_and_state_keeps_raw_transcript():
    history = []
    run_turn(text="I need a toy", history=history, tts_node=lambda s: {},
             agent=lambda t, **kw: {"intent": "unclear", "clarification_question": "How old is the child?"})
    assert history == [{"user": "I need a toy", "products": [], "question": "How old is the child?"}]
    state, _ = run_turn(text="she is 5", history=history, tts_node=lambda s: {},
                        agent=lambda t, **kw: _shopping(["Toy A"]))
    assert state["transcript"] == "she is 5"  # the UI shows what the user said, not the composed text
