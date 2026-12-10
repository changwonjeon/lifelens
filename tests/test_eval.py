# 합성 행사 자료로 전사 단독 및 다중 출처 위키의 정답과 원본 인용을 비교한다.
import json
from unittest.mock import Mock

from lifelens.autorag_client import SearchResult
from lifelens.config import LifeLensConfig
from lifelens.pipeline import ABSTENTION, LifeLensPipeline
from test_pipeline import START, deny_network, photo, put, text_pdf


# Each expected fact must also resolve to the relevant original for citation recall.
CASES = [
    ("How does AI change consumer choice?", {"photo": "shortlist", "transcript": "blind tasting"}),
    ("What are the submission deadline, artifacts and procedure?",
     {"pdf": "12:34, notebook + demo via portal"}),
    ("When and where is the director speaking?", {"photo": "14:20", "web": "Juniper Room"}),
    ("Which conference events and AutoRAG sessions are scheduled?",
     {"web": "studio tour", "photo": "retrieval clinic", "pdf": "indexing hackathon"}),
    ("What adaptation example did the speaker give?", {"transcript": "blind tasting"}),
    ("What is the quarterly revenue target?", {}),
]


class ExtractiveModel:
    slides = {
        "sample-1": "Consumer choice starts with a shortlist.",
        "sample-2": "The director speaks at 14:20. Conference events include a retrieval clinic.",
    }

    def extract_slide_observation(self, path):
        return dict(title="", ocr_text=self.slides[path.stem], key_points=[], uncertainty="", model="mock")

    def chat_text(self, prompt, system):
        request = json.loads(prompt)
        # Simple extractive model shared by both conditions. Ignore generic question words.
        terms = {word.lower().strip("?,") for word in request["query"].split() if len(word) >= 6}
        hits = {key: body for key, body in request["evidence"].items()
                if any(term in body.lower() for term in terms)}
        return json.dumps(dict(answer=" ".join(hits.values()), abstained=not hits, citation_keys=list(hits)))


def evaluate(root, data):
    rag = Mock()
    rag.search.side_effect = lambda _: SearchResult("", [
        {"source": str(path.relative_to(pipe.wiki_store.wiki_dir))}
        for path in sorted((pipe.wiki_store.wiki_dir / "sessions").glob("*.md"))])
    pipe = LifeLensPipeline(LifeLensConfig(data_dir=data), ExtractiveModel(), rag)
    report = pipe.ingest_folder(root, allow_web=False)
    assert report.errors == 0
    correct, recalled = [], []
    for question, expected in CASES:
        result = pipe.ask(question)
        assert result.search_mode == "autorag"
        if not expected:
            assert result.abstained and result.answer == ABSTENTION and not result.citations
            correct.append(True)
            continue
        correct.append(not result.abstained and all(fact in result.answer for fact in expected.values()))
        sources = [pipe.wiki_store.resolve_citation(ref.citation_key) for ref in result.citations]
        assert all(source == ref.source for source, ref in zip(sources, result.citations))
        recalled.append(all(any(source["kind"] == kind and fact in source["text"] for source in sources)
                            for kind, fact in expected.items()))
    again = pipe.ingest_folder(root, allow_web=False)
    assert again.errors == again.vl_calls == 0
    delta = again.wiki_update
    assert (delta.pages_updated, delta.sources_added, delta.log_entries_added, delta.diff_text) == (0, 0, 0, "")
    return sum(correct), sum(recalled)


def test_six_question_ab_eval(tmp_path, deny_network):
    root = tmp_path / "inputs"
    root.mkdir()
    put(root / "talk.json", dict(session_id="orchard", paragraphs=[
        dict(uuid="sample-speaker", start_utc=START.isoformat(), end_utc=START.isoformat(),
             text="Consumer choice adaptation example: blind tasting.")]))
    baseline = evaluate(root, tmp_path / "baseline")

    photo(root, 1, 0)
    photo(root, 2, 1)
    text_pdf(root / "guide.pdf", ["Submission: 12:34, notebook + demo via portal.",
                                 "Conference events include an AutoRAG indexing hackathon."])
    (root / "web").mkdir()
    (root / "web/program.md").write_text("The director speaks in Juniper Room. Conference events include a studio tour.")
    fusion = evaluate(root, tmp_path / "fusion")
    assert baseline == (2, 1)
    assert fusion == (6, 5)
