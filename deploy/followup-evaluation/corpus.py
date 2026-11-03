"""Download a fixed public corpus; never connects to the application database."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
from datetime import datetime, timezone
import httpx
import fitz

PAPERS = [
    ("dpr", "2004.04906v3", "Dense Passage Retrieval for Open-Domain Question Answering"),
    ("sparse_dense", "2005.00181v3", "Sparse, Dense, and Attentional Representations for Text Retrieval"),
    ("mpnn", "1704.01212v2", "Neural Message Passing for Quantum Chemistry"),
    ("moleculenet", "1703.00564v3", "MoleculeNet: A Benchmark for Molecular Machine Learning"),
    ("lora", "2106.09685v2", "LoRA: Low-Rank Adaptation of Large Language Models"),
    ("qlora", "2305.14314v1", "QLoRA: Efficient Finetuning of Quantized LLMs"),
]
QUERIES = [
    ("dual encoder dense passage retrieval for open domain question answering", ["dpr"]),
    ("sparse dense attentional representations retrieval long documents", ["sparse_dense"]),
    ("dense retriever BM25 top 20 passage accuracy", ["dpr"]),
    ("message passing neural networks molecular property quantum chemistry", ["mpnn"]),
    ("molecular machine learning benchmark metrics DeepChem", ["moleculenet"]),
    ("molecular symmetries invariant graph aggregation", ["mpnn"]),
    ("low rank adaptation frozen pretrained weights trainable matrices", ["lora"]),
    ("4 bit NormalFloat double quantization paged optimizers", ["qlora"]),
    ("quantized finetuning 65B model single 48GB GPU", ["qlora"]),
]
TASKS = [
    {"id": "research-retrieval", "role": "researcher", "papers": ["dpr", "sparse_dense"],
     "query": "Compare the retrieval representations and their limitations, cite original evidence. Do not claim results across different benchmarks are directly comparable."},
    {"id": "research-molecular", "role": "researcher", "papers": ["mpnn", "moleculenet"],
     "query": "Summarize molecular representations and evaluation conditions with source evidence. Distinguish the method paper from the benchmark paper."},
    {"id": "experiment-molecular", "role": "experimenter", "papers": ["mpnn", "moleculenet"],
     "query": "Propose an ablation of molecular message passing with baseline, controlled variables, seeds, data split and metrics. Cite sources; label every proposed setting as a proposal, not a reported experiment. Do not run code."},
    {"id": "experiment-lora", "role": "experimenter", "papers": ["lora", "qlora"],
     "query": "Propose a controlled ablation separating low-rank adaptation from quantization effects. Cite sources and explain feasibility limits. Do not invent empirical results or execute training."},
    {"id": "writing-retrieval", "role": "writer", "papers": ["dpr", "sparse_dense"],
     "query": "Draft a short related-work candidate comparing dense and sparse retrieval with exact source citations and limitations. Return in chat; do not save files."},
    {"id": "writing-lora", "role": "writer", "papers": ["lora", "qlora"],
     "query": "Draft a short related-work candidate distinguishing LoRA from QLoRA with source citations. Do not describe their reported numbers as our own experiments. Return in chat; do not save files."},
]

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    manifest = {"created_at": datetime.now(timezone.utc).isoformat(), "status": "corpus_preparation_only",
                "ingestion_acceptance": "not_run", "papers": [], "queries": QUERIES, "tasks": TASKS}
    target = args.output / "corpus-manifest.json"
    if target.exists():
        raise SystemExit("Output manifest already exists; choose a new evidence directory")
    with httpx.Client(timeout=90, follow_redirects=True, trust_env=False) as client:
        for key, version, title in PAPERS:
            entry = {"id": key, "version": version, "title": title, "source": "https://arxiv.org/abs/" + version,
                     "pdf_url": "https://arxiv.org/pdf/" + version}
            try:
                response = client.get(entry["pdf_url"])
                response.raise_for_status()
                data = response.content
                if not data.startswith(b"%PDF"):
                    raise ValueError("Expected PDF bytes")
                path = args.output / (key + ".pdf")
                with path.open("xb") as handle:
                    handle.write(data)
                with fitz.open(stream=data, filetype="pdf") as document:
                    entry["pages"] = len(document)
                    entry["evidence_preview"] = document[0].get_text()[:1500]
                entry.update(sha256=hashlib.sha256(data).hexdigest(), bytes=len(data), file=path.name, status="downloaded")
            except Exception as exc:
                entry.update(status="failed", error=type(exc).__name__ + ": " + str(exc)[:300])
            manifest["papers"].append(entry)
            print(key, entry["status"], flush=True)
    with target.open("x", encoding="utf-8") as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2)

if __name__ == "__main__":
    main()
