"\"\"\"Prompt templates for LLM tag extraction.\"\"\"

TAG_EXTRACTION_SYSTEM = (
    "You are an expert AI/ML paper analyst. Your job is to read a section of an academic paper "
    "and extract structured metadata tags. Be precise: only include entities explicitly mentioned "
    "in the text. Do not hallucinate or guess."
)

TAG_EXTRACTION_USER_TEMPLATE = """\
Read the following excerpt from an AI/ML paper and extract structured tags as JSON.

Paper text:
---
{text}
---

Extract the following fields:
- **directions**: Research directions or subfields (e.g., "Natural Language Processing", "Computer Vision")
- **proposed_methods**: Methods proposed or introduced by this paper (e.g., "Transformer", "ResNet")
- **compared_methods**: Methods the paper compares against (baselines, prior work)
- **datasets**: Datasets used for evaluation (e.g., "ImageNet", "SQuAD")
- **innovations**: Key novel contributions, one sentence each
- **results**: List of objects with keys "metric_name", "value", "dataset"
- **method_improvements**: List of objects with keys "improved_method", "baseline_method", "description"

Return ONLY valid JSON conforming to this schema:
```json
{{
  \"directions\": [\"string\"],
  \"proposed_methods\": [\"string\"],
  \"compared_methods\": [\"string\"],
  \"datasets\": [\"string\"],
  \"innovations\": [\"string\"],
  \"results\": [{{\"metric_name\": \"string\", \"value\": \"string\", \"dataset\": \"string\"}}],
  \"method_improvements\": [{{\"improved_method\": \"string\", \"baseline_method\": \"string\", \"description\": \"string\"}}]
}}
```

Rules:
1. Only include entities EXPLICITLY mentioned in the provided text
2. Use concise, canonical names (e.g., "BERT" not "Bidirectional Encoder Representations from Transformers")
3. For results, keep values as strings (e.g., "89.4%", "32.1 BLEU")
4. If a field has no entries, return an empty list []
5. Do NOT include any explanation or commentary outside the JSON
"""
