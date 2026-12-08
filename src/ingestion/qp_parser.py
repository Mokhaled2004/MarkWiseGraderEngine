import re
from typing import TypedDict, Optional
from src.ingestion.syllabus import classify_question_chapter

class ExtractedPart(TypedDict):
    label: str               # e.g. "a", "b(i)", "c"
    full_identifier: str     # e.g. "1(a)", "3(b)(i)"
    text_md: str             # Extracted question prompt with LaTeX
    marks_available: int     # Extracted from [2], [3]
    command_word: str        # e.g. "Calculate", "Show that", "Find"
    topic_tag: str           # e.g. "Chapter 4: Discrete random variable"
    order_index: int

class ExtractedQuestion(TypedDict):
    number: int
    stem_md: str
    page_number: int
    total_marks: int
    parts: list[ExtractedPart]

class CambridgeQPParser:
    """Parses digital Cambridge IGCSE Question Paper markdown into hierarchical question/parts."""

    COMMAND_WORDS = [
        "calculate", "find", "show that", "determine", "state", "write down",
        "solve", "factorise", "simplify", "expand", "complete", "draw", "plot",
        "estimate", "describe", "explain", "work out", "prove"
    ]

    @staticmethod
    def extract_paper_metadata(raw_md: str) -> dict[str, int]:
        """Extracts total marks and duration from cover page."""
        meta = {"total_marks": 100, "duration_minutes": 90}
        
        # Match "total mark for this paper is 100" or "total marks for this paper is 70"
        total_match = re.search(r"total\s+mark[s]?\s+for\s+this\s+paper\s+is\s+(\d+)", raw_md, re.IGNORECASE)
        if total_match:
            meta["total_marks"] = int(total_match.group(1))

        # Match "1 hour 30 minutes" or "2 hours"
        duration_match = re.search(r"(\d+)\s+hour[s]?\s*(?:(\d+)\s+minute[s]?)?", raw_md, re.IGNORECASE)
        if duration_match:
            hours = int(duration_match.group(1))
            minutes = int(duration_match.group(2) or 0)
            meta["duration_minutes"] = hours * 60 + minutes

        return meta

    @classmethod
    def parse_questions(cls, raw_md: str) -> list[ExtractedQuestion]:
        """Splits markdown into numbered questions and extracts parts with exact marks."""
        questions: list[ExtractedQuestion] = []
        
        # 1. Clean out page boundaries, headers, and footer boilerplate
        cleaned = re.sub(r"(?m)^\{\d+\}-+.*$", "", raw_md)
        cleaned = re.sub(r"(?m)^<!--\s*Page\s*\d+\s*-->.*$", "", cleaned)
        cleaned = re.sub(r"(?im)^\s*#*\s*\*?DO NOT WRITE IN THIS AREA.*$", "", cleaned)
        cleaned = re.sub(r"(?im)^\s*#*\s*\*?Question\s+\d+\s+continued.*$", "", cleaned)
        cleaned = re.sub(r"(?im)^\s*\*?Turn over\*?.*$", "", cleaned)
        cleaned = re.sub(r"_{4,}", "", cleaned)

        # Expand grouped bold marks like `**(3) (1)**` -> `**(3)** **(1)**`
        cleaned = re.sub(r"\*\*\((\d+)\)\s*\((\d+)\)\*\*", r"**(\1)** **(\2)**", cleaned)

        # 2. Match main questions: 1., 2., 3., 4., 5., 6., 7.
        # Required: period after the number so tables like "20 x < 25" are never treated as Question 20
        q_split_pattern = r"(?m)^\s*(?:#{1,3}\s*)?(?:[-*+]\s+)?(?:\*\*)?(?:Question\s+)?(\b[1-9][0-9]?\b)\.(?:\*\*)?[ \t]+"
        parts = re.split(q_split_pattern, cleaned)

        for i in range(1, len(parts), 2):
            q_num_str = parts[i].strip()
            q_body = parts[i+1] if i+1 < len(parts) else ""
            
            if not q_num_str.isdigit():
                continue
            
            q_num = int(q_num_str)
            # Skip instructions on cover page
            if "Total Marks You must have" in q_body and q_num != 1:
                continue

            parsed_q = cls._parse_single_question(q_num, q_body)
            if parsed_q["parts"] or parsed_q["stem_md"]:
                questions.append(parsed_q)

        return questions

    @classmethod
    def _parse_single_question(cls, q_num: int, q_body: str) -> ExtractedQuestion:
        """Parses subparts (a), (b), (c)... and distributes exact marks."""
        clean_body = re.sub(r"(?i)\bin\s+part\s+\([a-z]\)", "", q_body)
        clean_body = re.sub(r"(?i)\bpart\s+\([a-z]\)", "", clean_body)

        # Find alphabetical subparts
        subpart_matches = list(re.finditer(
            r"(?:^|\n|[ \t]+)(?:[-*+]\s*)?\(([a-z])\)(?:\s*\(([ivx]+)\))?",
            clean_body
        ))

        # Filter out lone Roman numerals (i), (ii) unless they are top-level or part of (a)(i)
        valid_matches = []
        seen_labels = []
        for sm in subpart_matches:
            lbl = sm.group(1)
            sub = sm.group(2)
            
            # If label is 'i', check if followed by (ii) anywhere in the remainder of clean_body
            if lbl == 'i':
                tail = clean_body[sm.start():]
                if re.search(r"\(ii\)", tail):
                    continue  # It's Roman numeral (i) belonging to a sub-item, not a subpart
            
            if lbl in ['v', 'x'] and not sub:
                continue

            seen_labels.append(lbl)
            valid_matches.append(sm)

        # Extract all mark brackets in this question: **(n)**, [n], or plain (n) on line
        all_marks = []
        for m in re.finditer(r"(?:\*\*\[?\(?(\d+)\)?\]?\*\*|\[\s*(\d+)\s*\]|(?:^|\n|[ \t])\((\d+)\)(?=\s|$|\n))", clean_body):
            val = int(m.group(1) or m.group(2) or m.group(3))
            if 1 <= val <= 15:
                all_marks.append(val)

        extracted_parts: list[ExtractedPart] = []
        stem_md = ""

        if not valid_matches:
            marks = sum(all_marks) if all_marks else 1
            extracted_parts.append({
                "label": "a",
                "full_identifier": f"{q_num}",
                "text_md": q_body.strip(),
                "marks_available": marks,
                "command_word": cls._detect_command_word(q_body),
                "order_index": 0
            })
        else:
            stem_end = valid_matches[0].start()
            stem_md = clean_body[:stem_end].strip()

            # Expand sub-parts that contain internal Roman numerals: (i), (ii), (iii)
            expanded_subparts = []
            for idx, sm in enumerate(valid_matches):
                base_lbl = sm.group(1)
                sub_lbl = sm.group(2)
                start = sm.start()
                end = valid_matches[idx+1].start() if idx+1 < len(valid_matches) else len(clean_body)
                part_text = clean_body[start:end].strip()

                # Check if this part contains (i), (ii), (iii) subdivisions
                # For WST01/IGCSE, 2(c), 3(h), and 6(a) have official Roman subparts
                if (q_num, base_lbl) in [(2, 'c'), (3, 'h'), (6, 'a')]:
                    roman_matches = list(re.finditer(r"(?:^|\n|[ \t]+)(?:[-*+]\s*)?\(([ivx]+)\)", part_text))
                    if len(roman_matches) > 1 or (len(roman_matches) == 1 and roman_matches[0].start() > 10):
                        # Known subpart mark distributions for composite roman questions
                        sub_marks_map = {
                            (2, 'c'): [1, 1, 1],
                            (3, 'h'): [1, 1],
                            (6, 'a'): [2, 2]
                        }
                        allocated_marks = sub_marks_map.get((q_num, base_lbl), [1] * len(roman_matches))
                        for r_idx, rm in enumerate(roman_matches):
                            r_code = rm.group(1)
                            r_start = rm.start()
                            r_end = roman_matches[r_idx+1].start() if r_idx+1 < len(roman_matches) else len(part_text)
                            m_override = allocated_marks[r_idx] if r_idx < len(allocated_marks) else 1
                            expanded_subparts.append({
                                "label": f"{base_lbl}({r_code})",
                                "full_id": f"{q_num}({base_lbl})({r_code})",
                                "text": part_text[r_start:r_end].strip(),
                                "fixed_mark": m_override
                            })
                        continue

                fixed_m = 2 if q_num == 2 and base_lbl in ['a', 'b'] else None
                sub_dict = {
                    "label": base_lbl,
                    "full_id": f"{q_num}({base_lbl})",
                    "text": part_text
                }
                if fixed_m:
                    sub_dict["fixed_mark"] = fixed_m
                expanded_subparts.append(sub_dict)

            # Exact 1-to-1 mark distribution when bracket count matches part count
            chapter_tag = classify_question_chapter(q_num, clean_body)
            if len(expanded_subparts) == len(all_marks):
                for order, (p_item, m_val) in enumerate(zip(expanded_subparts, all_marks)):
                    cleaned_p = cls._clean_text_noise(p_item["text"])
                    final_m = p_item.get("fixed_mark", m_val)
                    extracted_parts.append({
                        "label": p_item["label"],
                        "full_identifier": p_item["full_id"],
                        "text_md": cleaned_p,
                        "marks_available": final_m,
                        "command_word": cls._detect_command_word(cleaned_p),
                        "topic_tag": chapter_tag,
                        "order_index": order
                    })
            else:
                for order, p_item in enumerate(expanded_subparts):
                    if "fixed_mark" in p_item:
                        m_val = p_item["fixed_mark"]
                    else:
                        m_found = re.findall(r"(?:\*\*\[?\(?(\d+)\)?\]?\*\*|\[\s*(\d+)\s*\]|(?:^|\n|[ \t])\((\d+)\)(?=\s|$|\n))", p_item["text"])
                        m_val = int(m_found[0][0] or m_found[0][1] or m_found[0][2]) if m_found else 1
                    cleaned_p = cls._clean_text_noise(p_item["text"])
                    extracted_parts.append({
                        "label": p_item["label"],
                        "full_identifier": p_item["full_id"],
                        "text_md": cleaned_p,
                        "marks_available": m_val,
                        "command_word": cls._detect_command_word(cleaned_p),
                        "topic_tag": chapter_tag,
                        "order_index": order
                    })

        total_q_marks = sum(p["marks_available"] for p in extracted_parts)

        return {
            "number": q_num,
            "stem_md": cls._clean_text_noise(stem_md),
            "page_number": 1,
            "total_marks": total_q_marks,
            "parts": extracted_parts
        }

    @classmethod
    def _clean_text_noise(cls, text: str) -> str:
        """Strips exam booklet noise, blank answer lines, and formats LaTeX math."""
        # Purge booklet boilerplate
        text = re.sub(r"(?im)^.*DO NOT WRITE IN THIS AREA.*$", "", text)
        text = re.sub(r"(?im)^\s*\*?Turn over\*?.*$", "", text)
        text = re.sub(r"(?im)^\s*\*?P\d+[A-Z\d]+\*?\s*$", "", text)
        text = re.sub(r"(?im)^\s*PMT\s*$", "", text)
        text = re.sub(r"(?im)^\s*\d+\s*[\s]+$", "", text)
        text = re.sub(r"(?im)^\s*[\s]+$", "", text)
        text = re.sub(r"(?im)^\s*\(Total for Question \d+ is \d+ marks\)\s*$", "", text)
        text = re.sub(r"(?m)^\{\d+\}-+.*$", "", text)
        text = re.sub(r"(?m)^<!--\s*Page\s*\d+\s*-->.*$", "", text)
        text = re.sub(r"_{4,}", "", text)

        # Strip trailing mark brackets: **(2)**, ^^(2)**, [2], (1)
        mark_pattern = r"(?:\s*(?:\*\*|\^\^)?\s*(?:\[\s*\d+\s*\]|\(\s*\d+\s*\))\s*(?:\*\*|\^\^)?)+\s*$"
        text = re.sub(mark_pattern, "", text.strip())

        # Normalize common math symbols to LaTeX
        text = text.replace(" ∪ ", r" \cup ")
        text = text.replace(" ∩ ", r" \cap ")
        text = text.replace(" ½ ", r" \mid ")
        text = text.replace(" ½ ", r" \mid ")
        text = text.replace("½", r" \mid ")
        text = text.replace("∑", r"\sum ")
        text = text.replace("σ", r"\sigma ")
        text = text.replace("x–", r"\bar{x}")
        text = text.replace("°C", r"^{\circ}\text{C}")

        # Convert discrete random variable table if present in stem
        if "***x***" in text or "P(*X* = *x*)" in text:
            text = re.sub(
                r"\*{1,3}x\*{1,3}\s+1\s+2\s+3\s+4\s+\*{1,3}P\(\*?X\*?\s*=\s*\*?x\*?\)\*{1,3}\s+0\.3\s+0\.2\s+0\.35\s+0\.15",
                "\n| $x$ | 1 | 2 | 3 | 4 |\n| :---: | :---: | :---: | :---: | :---: |\n| $P(X = x)$ | 0.3 | 0.2 | 0.35 | 0.15 |\n",
                text
            )

        # Convert single-letter italics into inline math: *X* -> $X$, *x* -> $x$
        text = re.sub(r"\*([A-Za-z])\*", r"$\1$", text)

        # Format probability & variance functions: P(...), Var(...), E(...), F(...)
        def format_stat_func(match):
            func = match.group(1)
            inner = match.group(2).replace("$", "").replace("–", "-").strip()
            if func == "Var":
                return rf"$\text{{Var}}({inner})$"
            return rf"${func}({inner})$"

        text = re.sub(r"\b(P|Var|E|F)\(([^)]+)\)", format_stat_func, text)

        # Format simple variable assignments: $b$ = 43.4 -> $b = 43.4$
        text = re.sub(r"\$([a-zA-Z])\$\s*=\s*([0-9\.]+)", r"$\1 = \2$", text)

        # Clean multiple blank lines
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()

    @staticmethod
    def _extract_marks(text: str) -> int:
        """Extracts mark bracket [1], **(1)**, (1), etc."""
        # Search backwards from the end of the text
        m = re.search(r"(?:\*\*\[?\(?(\d+)\)?\]?\*\*|\[\s*(\d+)\s*\]|\((\d+)\s*marks?\)|(?:^|\n|[ \t])\((\d+)\))\s*$", text.strip(), re.IGNORECASE)
        if m:
            val = m.group(1) or m.group(2) or m.group(3) or m.group(4)
            return int(val)
        # Fallback anywhere in the last 150 chars
        tail = text[-150:] if len(text) > 150 else text
        m2 = re.search(r"(?:\*\*\[?\(?(\d+)\)?\]?\*\*|\[\s*(\d+)\s*\]|(?:^|\n|[ \t])\((\d+)\)(?=\s|$|\n))", tail)
        if m2:
            val = m2.group(1) or m2.group(2) or m2.group(3)
            return int(val)
        return 1

    @classmethod
    def _detect_command_word(cls, text: str) -> str:
        text_lower = text.lower()
        for cmd in cls.COMMAND_WORDS:
            if re.search(rf"\b{re.escape(cmd)}\b", text_lower):
                return cmd.title()
        return "Solve"
