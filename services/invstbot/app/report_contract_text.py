"""Project recognizable internal research envelopes into reader-facing text.

This is presentation only. It neither validates evidence nor changes tool or
research contracts. Ordinary JSON, nested user data and code examples stay data.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping

_CHILD_ENVELOPE_KEYS = {
    "schema_version", "trace_id", "packet_type", "subtask_id", "scope_hash", "objective",
    "named_dimensions", "dimension_contracts", "source_requirements", "public_label", "status",
    "guide_type", "data_status", "coverage", "answers", "facts", "calculations", "gaps", "errors",
    "summary", "material", "runtime", "budget", "usage",
}


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def research_material_notes(coverage, answers) -> str:
    """Keep answers and their limitations without dimension IDs or gate fields."""
    notes = []
    if isinstance(coverage, Mapping):
        for key, label in (("covered_dimensions", "已研究的问题"),
                           ("missing_dimensions", "尚未回答的问题")):
            values = coverage.get(key)
            if isinstance(values, list):
                names = [_text(item) for item in values if _text(item)]
                if names:
                    notes.append(label + "：" + "；".join(names))
    if isinstance(answers, list):
        for item in answers:
            if not isinstance(item, Mapping):
                continue
            question, answer = _text(item.get("question")), _text(item.get("answer"))
            if not answer:
                continue
            status = item.get("status")
            label = {"partial": "部分回答", "missing": "尚待确认"}.get(status, "回答") if isinstance(status, str) else "回答"
            notes.append(("问题：" + question + "\n" if question else "") + label + "：" + answer)
    return "\n\n".join(notes)


def _research_envelope(value) -> bool:
    if not isinstance(value, dict):
        return False
    contracts, answers = value.get("dimension_contracts"), value.get("answers")
    # A schema_version or an answers field alone is ordinary user data. Require
    # the platform-specific dimension binding and status vocabulary instead.
    bound_answers = (isinstance(answers, list) and bool(answers) and all(
        isinstance(item, dict) and _text(item.get("dimension_id"))
        and isinstance(item.get("answer"), str)
        and isinstance(item.get("status"), str)
        and item.get("status") in {"answered", "partial", "missing"}
        for item in answers))
    bound_contracts = (isinstance(contracts, list) and bool(contracts) and all(
        isinstance(item, dict) and _text(item.get("id")) and _text(item.get("question"))
        for item in contracts))
    # These are the fields emitted by _child_result_contract, plus the model's
    # original claims field. Unknown business fields keep the entire JSON data.
    known_keys = _CHILD_ENVELOPE_KEYS | {"claims"}
    if "status" in value and value["status"] not in ("success", "partial", "failed"):
        return False
    versioned = type(value.get("schema_version")) is int and value["schema_version"] == 1
    return bool(set(value) <= known_keys and (bound_answers and bound_contracts
                                             or versioned and (bound_answers or bound_contracts)))


def _envelope_text(value) -> str | None:
    if not isinstance(value, dict):
        return None
    ask = value.get("ask_user")
    if (set(value) == {"ask_user"} and isinstance(ask, dict) and _text(ask.get("question"))
            and set(ask) <= {"question", "choices", "allow_custom", "answered", "answer"}
            and ("choices" not in ask or isinstance(ask["choices"], list)
                 and all(isinstance(choice, str) for choice in ask["choices"]))):
        choices = ["- " + choice.strip() for choice in ask.get("choices", []) if choice.strip()]
        return "\n".join([ask["question"].strip(), *choices])
    if not _research_envelope(value):
        return None
    contracts = value.get("dimension_contracts")
    contracts = contracts if isinstance(contracts, list) else []
    raw_answers = value.get("answers")
    raw_answers = raw_answers if isinstance(raw_answers, list) else []
    claims = [item for key in ("claims", "facts") for item in
              (value[key] if isinstance(value.get(key), list) else [])]
    questions = {item["id"]: item["question"] for item in contracts
                 if isinstance(item, dict) and isinstance(item.get("id"), str)
                 and isinstance(item.get("question"), str)}
    answers = [{**item, "question": questions.get(_text(item.get("dimension_id")), item.get("question", ""))}
               for item in raw_answers if isinstance(item, dict)]
    sections = [_text(value.get("summary")), _text(value.get("material")),
                research_material_notes(value.get("coverage"), answers)]
    for claim in claims:
        if not isinstance(claim, dict) or not _text(claim.get("statement")):
            continue
        statement = _text(claim["statement"])
        if claim.get("kind") == "inference":
            statement = "推断：" + statement
        if _text(claim.get("as_of")):
            statement += "（截至" + claim["as_of"].strip() + "）"
        chain = claim.get("reasoning_chain")
        if isinstance(chain, list):
            reasons = [_text(item) for item in chain if _text(item)]
            if reasons:
                statement += "\n依据：" + "；".join(reasons)
        if _text(claim.get("would_change_if")):
            statement += "\n判断失效条件：" + claim["would_change_if"].strip()
        sections.append(statement)
    gaps = value.get("gaps")
    if isinstance(gaps, list):
        sections.extend("需要确认：" + gap["description"].strip() for gap in gaps
                        if isinstance(gap, dict) and _text(gap.get("description")))
    # Preserve genuine content; a contract containing only IDs has no prose.
    return "\n\n".join(dict.fromkeys(section for section in sections if section))


def project_internal_contract_json(value: str) -> str:
    """Unwrap bare platform JSON, preserving fenced/indented/user JSON exactly.

    Decode complete outer objects only. Never regex-delete lines with generic
    keys, numeric values, braces in quoted strings or JSON-looking prose.
    """
    original = str(value or "")
    protected_ranges = []
    fence = ""
    comment = False
    offset = 0
    for line in original.splitlines(keepends=True):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line.rstrip("\r\n"))
        protected = bool(fence or comment or marker or "<!--" in line
                         or line.startswith(("    ", "\t")))
        if protected:
            protected_ranges.append((offset, offset + len(line)))
        else:
            for inline in re.finditer(r"(`+)(.+?)\1(?!`)", line):
                protected_ranges.append((offset + inline.start(), offset + inline.end()))
        offset += len(line)
        if comment:
            comment = "-->" not in line
        elif not fence and "<!--" in line:
            comment = "-->" not in line.split("<!--", 1)[1]
        if marker and not comment:
            if not fence:
                fence = marker[1]
            elif marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = ""
    decoder, cursor, range_index = json.JSONDecoder(), 0, 0
    rendered = []
    while cursor < len(original):
        match = re.search(r"[\[{]", original[cursor:])
        if not match:
            rendered.append(original[cursor:])
            break
        start = cursor + match.start()
        while range_index < len(protected_ranges) and protected_ranges[range_index][1] <= start:
            range_index += 1
        if range_index < len(protected_ranges) and protected_ranges[range_index][0] <= start:
            end = protected_ranges[range_index][1]
            rendered.append(original[cursor:end])
            cursor = end
            continue
        rendered.append(original[cursor:start])
        try:
            payload, size = decoder.raw_decode(original[start:])
        except json.JSONDecodeError:
            rendered.append(original[start])
            cursor = start + 1
            continue
        except (ValueError, RecursionError):
            # Numeric/depth limits are decoder limits, not proof of malformed
            # user data. Do not descend into an unknown object's nested values.
            rendered.append(original[start:])
            break
        projected = _envelope_text(payload)
        rendered.append(original[start:start + size] if projected is None else projected)
        cursor = start + size
    return "".join(rendered)
