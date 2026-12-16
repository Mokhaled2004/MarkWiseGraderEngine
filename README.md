# MarkWise Grader Engine (`MarkWiseGraderEngine`)

High-concurrency Python/FastAPI AI grading, visual indexing, rubric auditing, and diagnostic PDF generation engine.

## Implemented Features

### Multi-Provider AI & Job Queue
- **Async Neon Postgres Job Queue** (`src/correction/job_queue.py`) with configurable worker concurrency (`4` workers per instance)
- **Multi-Provider VLM Clients** (`src/correction/providers/`): Gemini, NVIDIA NIM, Groq, and OpenRouter clients with retry & fallback handling

### Exam Ingestion & Slicing
- **Paper & Mark Scheme Parsers** (`src/ingestion/qp_parser.py`, `ms_parser.py`, `marker_engine.py`, `paper_ingestion_service.py`)
- **Visual Page Indexer & PDF Slicer** (`src/correction/pdf_slicer.py`, `grader.py`): Maps student handwritten pages to exact question numbers and slices only the relevant pages per question
- **Classified Worksheet Matcher** (`src/correction/classified_matcher.py`, `classified_service.py`)

### Grading, Auditing & Golden Rules
- **Dual-Pass Transcription** (`src/correction/transcription.py`) with **arithmetic alert verification**
- **Rubric Auditor & Math Gates** (`src/correction/rubric_auditor.py`, `src/correction/auditor/mark_gates.py`, `math_checks.py`, `validator.py`) enforcing strict M/A/B mark dependencies and blank-part recovery
- **Golden Rules Generator** (`src/correction/golden_rules.py`): Enriches lost marks with concise, actionable exam rules

### PDF Generation & Reporting
- **Diagnostic Report PDF** (`src/correction/pdf/diagnostic_report.py`): Executive scorecard, recovery ladder, behavioural breakdown, and senior examiner audit
- **Parent Report PDF** (`src/correction/pdf/parent_report.py`) & **Progress Report PDF** (`src/correction/pdf/progress_report.py`)

---

## New Overpowered Features to Build Next

1. **Auto-Deskew & Page Rotation Correction**
   - Detect `90° / 180° / 270°` rotated or skewed phone scans using fast orientation checks before Visual Indexing & Transcription.
2. **Dedicated Diagram, Graph & Sketch Grader**
   - Specialized vision pass for curve sketches, Venn diagrams, tree diagrams, and normal distribution shaded regions (verifying axes, intercepts, asymptotes, and shading).
3. **Per-Job Token, Latency & Cost Telemetry**
   - Persist exact input/output tokens, provider used, and estimated USD cost per `job_id` in Neon for live unit-economics monitoring.
4. **Confidence-Based Flagging (`Needs Human Review`)**
   - Flag low-confidence handwriting reads (ambiguous digits like `3` vs `8`, heavy scribbling) so teachers/students see an exact *"Verify Q4(b)"* indicator.
5. **Dynamic Provider Health Router & Circuit Breaker**
   - Track real-time 503/429 rates and p95 latency per model/provider and automatically route traffic to the healthiest endpoint without stalling the queue.
6. **Webhook / Push Completion Events**
   - Push completion events directly to Next.js / WhatsApp / Email workers when a job finishes instead of relying solely on client polling.
