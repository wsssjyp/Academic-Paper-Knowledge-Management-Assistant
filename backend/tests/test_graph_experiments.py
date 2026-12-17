from types import SimpleNamespace

from app.services.graph_experiments import compare, verified_experiments
from app.models.research import ExperimentEvidence
from app.services.research_records import bind_span


def test_experiment_requires_verbatim_evidence_and_exact_value():
    quote = "Model A reports F1 95.2 on SQuAD using the validation split."
    record = dict(method="Model A", metric="F1", dataset="SQuAD", value="95",
                  split="validation", protocol="five seeds", evidence_quote=quote)
    paper = SimpleNamespace(paper_id="a", experiments=[record])
    chunk = SimpleNamespace(paper_id="a", chunk_id="a0", content=quote)
    assert not verified_experiments(paper, [chunk])
    record["value"] = "95.2"
    verified, source = verified_experiments(paper, [chunk])[0]
    assert source is chunk
    assert verified["split"] == "validation"
    assert verified["protocol"] == ""
    assert not verified_experiments(paper, [SimpleNamespace(
        paper_id="a", chunk_id="a0", content=quote.replace("95.2", "91.2"),
    )])


def test_comparison_reports_missing_and_mismatched_conditions():
    row = dict(dataset="SQuAD", metric="F1", task="QA", dataset_version="2.0",
               split="validation", unit="points", protocol="five seeds")
    assert compare(row, row)["status"] == "matching_reported_conditions"
    assert compare(row, {**row, "protocol": ""}) == {
        "status": "unknown_conditions", "missing": ["protocol"], "different": [],
    }
    assert compare(row, {**row, "split": "test", "unit": ""}) == {
        "status": "different_conditions", "missing": ["unit"], "different": ["split"],
    }


def multi_source_experiment():
    texts = ["Table 1: Model A reports 95.2 points.",
             "Table 1 reports F1 on SQuAD version 2.0.",
             "Table 1 uses the validation split with five seeds."]
    chunks = [SimpleNamespace(paper_id="a", chunk_id=f"a{i}", chunk_index=i,
                              content=text, metadata_json={"parsing_revision": "r1"})
              for i, text in enumerate(texts)]
    spans = [ExperimentEvidence(quote=texts[i], chunk_index=i, fields=fields)
             for i, fields in enumerate([
                 ["method", "value", "unit"], ["dataset", "metric", "dataset_version"], ["split", "protocol"],
             ])]
    record = dict(method="Model A", dataset="SQuAD", metric="F1", value="95.2", unit="points",
                  dataset_version="2.0", split="validation", protocol="five seeds", scope="Table 1",
                  evidence_quote=texts[0], evidence=[bind_span(span, chunks, "a").model_dump() for span in spans])
    return SimpleNamespace(paper_id="a", experiments=[record]), chunks


def test_multi_source_experiment_keeps_field_level_provenance():
    paper, chunks = multi_source_experiment()
    row, anchor = verified_experiments(paper, chunks)[0]
    assert anchor is chunks[0]
    assert row["source_chunk_ids"] == ["a0", "a1", "a2"]
    assert row["field_evidence"]["dataset"][0]["chunk_id"] == "a1"
    assert row["protocol"] == "five seeds"
    chunks[2].content += " changed"
    row, _ = verified_experiments(paper, chunks)[0]
    assert row["protocol"] == row["split"] == ""
    chunks[1].metadata_json["parsing_revision"] = "r2"
    assert not verified_experiments(paper, chunks)


def test_unrelated_tables_and_other_papers_cannot_supply_missing_fields():
    paper, chunks = multi_source_experiment()
    # Rebinding proves the quote is real, but not that it belongs to Table 1.
    chunks[1].content = chunks[1].content.replace("Table 1", "Table 2")
    span = ExperimentEvidence(fields=["dataset", "metric"], quote=chunks[1].content, chunk_index=1)
    paper.experiments[0]["evidence"][1] = bind_span(span, chunks, "a").model_dump()
    assert not verified_experiments(paper, chunks)
    chunks[1].content = chunks[1].content.replace("Table 2", "Table 1")
    chunks[1].paper_id = "other"
    assert not verified_experiments(paper, chunks)


def test_extra_training_data_and_backbone_are_comparison_conditions():
    row = dict(dataset="SQuAD", metric="F1", task="QA", dataset_version="2.0",
               split="validation", unit="points", protocol="five seeds", backbone="BERT-base")
    assert "backbone" in compare(row, {**row, "backbone": "BERT-large"})["different"]
    assert "extra_training_data" in compare(row, {**row, "extra_training_data": "Wikipedia"})["missing"]
