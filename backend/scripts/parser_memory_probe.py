"""Offline ~200 MB valid-PDF preprocessing probe; never contacts MinerU or SQL.

Run from backend: python -m scripts.parser_memory_probe --output <isolated-dir>
The explicit local capacity provider is for this offline probe only.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import multiprocessing
import random
import time
from contextlib import asynccontextmanager
from pathlib import Path

import psutil


def generate(path: str, pages: int) -> None:
    import fitz
    rng = random.Random(20261105)
    with fitz.open() as doc:
        for number in range(pages):
            page = doc.new_page()
            page.insert_text((40, 40), f"Parser memory probe page {number + 1}")
            image = b"P6\n1024 1024\n255\n" + rng.randbytes(1024 * 1024 * 3)
            page.insert_image(fitz.Rect(40, 70, 540, 570), stream=image)
        doc.save(path)


class OfflineCapacity:
    @asynccontextmanager
    async def capacity(self, *args, **kwargs):
        yield None


async def probe(directory: Path, pages: int) -> dict:
    from app.services.pdf_process import run_pdf
    from app.services.parser_resources import ParserLimits
    directory.mkdir(parents=True, exist_ok=True)
    source = directory / "sample.pdf"
    if not source.exists():
        process = multiprocessing.get_context("spawn").Process(target=generate, args=(str(source), pages))
        process.start()
        while process.is_alive():
            await asyncio.sleep(.1)
        process.join()
        if process.exitcode:
            raise RuntimeError(f"Fixture generation failed: {process.exitcode}")
    root = directory / "parsed"
    root.mkdir(exist_ok=True)
    parent = psutil.Process()
    initial = parent.memory_info().rss
    peak_parent, peak_tree = initial, initial
    stopped = asyncio.Event()
    async def sample():
        nonlocal peak_parent, peak_tree
        while not stopped.is_set():
            rss = parent.memory_info().rss
            total = rss
            for child in parent.children(recursive=True):
                try:
                    total += child.memory_info().rss
                except psutil.Error:
                    pass
            peak_parent, peak_tree = max(peak_parent, rss), max(peak_tree, total)
            await asyncio.sleep(.02)
    sampling = asyncio.create_task(sample())
    started = time.monotonic()
    limits = ParserLimits()
    try:
        paper = await run_pdf("inspect", source, limits=limits, resources=OfflineCapacity())
        state = await run_pdf("prepare", source, root=root,
            state={"strategy": "split_only"}, limits=limits, resources=OfflineCapacity())
    finally:
        stopped.set()
        await sampling
    batches = state["batches"]
    ranges = [(b["start_page"], b["end_page"]) for b in batches]
    assert ranges[0][0] == 1 and ranges[-1][1] == pages
    assert all(left[1] + 1 == right[0] for left, right in zip(ranges, ranges[1:]))
    assert all((root / b["filename"]).stat().st_size <= limits.batch_pdf_bytes for b in batches)
    assert all(end - start + 1 <= limits.batch_pdf_pages for start, end in ranges)
    return {"mode": "offline_local_preprocessing", "remote_parser_tested": False,
        "source_bytes": source.stat().st_size, "pages": pages, "batches": len(batches),
        "paper_id": paper.paper_id, "elapsed_seconds": round(time.monotonic() - started, 3),
        "parent_initial_rss": initial, "parent_peak_rss": peak_parent,
        "parent_rss_delta": peak_parent - initial, "process_tree_peak_rss": peak_tree,
        "contiguous_pages": True, "all_batches_within_limits": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--pages", type=int, default=64)
    args = parser.parse_args()
    result = asyncio.run(probe(args.output.resolve(), args.pages))
    (args.output / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
