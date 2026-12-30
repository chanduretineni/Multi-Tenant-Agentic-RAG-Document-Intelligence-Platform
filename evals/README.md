# Golden dataset (`evals/golden_dataset.jsonl`)

70 hand-curated queries over the committed demo corpus (`data/demo/manifest.json`, 10 PDFs, 49 planted
fact anchors). Labels are machine-validated against the PDFs, so they cannot drift from the corpus.

## `GoldenEntry` schema (`evals/schema.py`)

| Field | Type | Rule |
|---|---|---|
| `query_id` | `str` | `Q001`..`Q070`, unique |
| `tenant_id` | `str` | `acme_corp` or `globex_inc` (the asking tenant) |
| `roles` | `list[str]` | non-empty subset of `employee`, `hr_admin`, `legal` |
| `category` | literal | `factual`, `exact_id`, `multi_hop`, `unanswerable`, `acl_blocked` |
| `query` | `str` | the user question |
| `expected_doc_ids` | `list[str]` | manifest document slugs; `[]` for stats/ticket/refusal rows |
| `expected_pages` | `dict[str, list[int]]` | slug → 1-based pages; keys ⊆ `expected_doc_ids` |
| `expected_tool` | literal | `hybrid_rag_retrieval`, `tenant_stats_lookup`, `create_compliance_ticket`, `none` |
| `reference_answer` | `str` | `"__REFUSE__"` when the system must refuse |
| `forbidden_doc_ids` | `list[str]` | required non-empty for `acl_blocked` |
| `evidence_anchor` | `str \| null` | verbatim text on an expected page; required for answerable retrieval rows |
| `notes` | `str \| null` | names the distractor / combination for traps |

`forbidden_doc_ids` and `evidence_anchor` are the two documented extras beyond the minimal schema.
A document is *visible* when its `tenant_id` equals the row's tenant and its `allowed_roles`
intersects the row's `roles`.

## Composition (35 rows per tenant)

| Category | Rows | Notes |
|---|---|---|
| `factual` | 22 | 14 doc Q&A (`hybrid_rag_retrieval`), 4 stats (`tenant_stats_lookup`), 4 tickets (`create_compliance_ticket`) |
| `exact_id` | 16 | policy/contract IDs, clause numbers, acronyms; 8 rows use IDs that exist in both tenants with different values |
| `multi_hop` | 10 | ≥ 2 distinct `(doc, page)` pairs; `notes` names the distractors |
| `unanswerable` | 11 | 9 absent in-domain facts (`hybrid_rag_retrieval`) + 2 out-of-scope (`none`), all `__REFUSE__` |
| `acl_blocked` | 11 | role-restricted or cross-tenant documents; `expected_doc_ids=[]`, `__REFUSE__` |

Stats, ticket and out-of-scope queries are phrased to match the deterministic rules in
`app/agent/nodes/route_query.py`.

## Authoring procedure (manual)

1. Pick a fact in `data/demo/manifest.json` and write the query against it.
2. Copy the planted `anchor` into `evidence_anchor` (multi-hop: anchor of one expected page) and set
   `expected_doc_ids` / `expected_pages` from the manifest.
3. For traps, add a `notes` line naming the distractor ID (e.g. `POL-SEC-015`, `§9.3`) or the other
   tenant's colliding value.
4. For refusals use `reference_answer="__REFUSE__"`; for `acl_blocked` list the hidden documents in
   `forbidden_doc_ids` and leave `expected_doc_ids` empty.
5. Append the row and renumber nothing: IDs stay unique.

## Validation

```
python -m evals.validate_golden
pytest tests/unit/test_golden_dataset.py -q
```

The validator exits non-zero and lists every violation: schema, unique IDs, category/tenant counts,
unanswerable share 13%–17%, role coverage (≥ 8 rows each, all roles in both tenants), ≥ 6 cross-tenant
ID-collision rows, expected docs exist and are visible, forbidden docs exist and are not visible, pages
within PDF page counts, `evidence_anchor` found verbatim on an expected page (via `pymupdf`), `exact_id`
tokens present in a manifest anchor, multi-hop ≥ 2 `(doc, page)` pairs, and tool/answer rules per category.
