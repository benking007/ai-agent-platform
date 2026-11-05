"""Compile the supplied finite JSON contracts; never accept arbitrary schemas from HTTP."""
from datetime import date, datetime
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, create_model, model_validator


class ContractRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)

    @model_validator(mode="after")
    def bounded_query(self):
        values = self.model_dump(exclude_none=True)
        for start, end in (("beginDate", "endDate"), ("beginTime", "endTime")):
            if start in values and end in values and values[start] > values[end]:
                raise ValueError("begin must not exceed end")
        for name, value in values.items():
            if isinstance(value, list) and len(value) != len(set(str(x) for x in value)):
                raise ValueError("duplicate selectors")
            if name.lower().endswith(("date", "time")) and isinstance(value, str):
                parser = datetime.fromisoformat if name.endswith("Time") else date.fromisoformat
                parser(value)
        return self


class ContractResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)


def _type(schema, name, response=False):
    kind = schema.get("type", "string")
    if kind == "object":
        return compile_model(name, schema, response=response)
    if kind == "array":
        return list[_type(schema.get("items", {}), name + "Item", response)]
    # The source has truncated enum lists contradicting its prose. Do not turn
    # those into restrictive enums. Callers retain the raw reference separately.
    return {"string": str, "integer": int, "number": float, "boolean": bool}.get(kind, Any)


def compile_model(name, schema, *, response=False):
    fields = {}
    required = set(schema.get("required", ()))
    for field, spec in schema.get("properties", {}).items():
        annotation = _type(spec, name + re.sub(r"\W", "", field).title(), response)
        default = ... if field in required else None
        constraints = {}
        if not response:
            kind = spec.get("type")
            if kind == "array":
                constraints.update(max_length=20)
            if kind == "string":
                constraints.update(max_length=2000 if field == "query" else 200)
            if field == "pageNum":
                default = 1
                constraints.update(ge=1, le=100000)
            if field == "pageSize":
                default = 100
                constraints.update(ge=1, le=500)
            if field == "contentLength":
                default = 2000
                constraints.update(ge=1, le=2000)
        fields[field] = (annotation | None if default is None else annotation,
                         Field(default=default, description=spec.get("description", ""), **constraints))
    return create_model(name, __base__=ContractResponse if response else ContractRequest, **fields)


def request_schema(entry):
    if entry["method"] != "GET":
        return entry["requestSchema"]
    props = {}
    required = []
    for p in entry["parameters"]:
        kind = p.get("type", "string").split("<")[0]
        props[p["name"]] = {"type": "integer" if kind == "integer" else "string",
                            "description": p.get("description", "")}
        if p.get("required") == "是":
            required.append(p["name"])
    return {"type": "object", "properties": props, "required": required}


def models(entry):
    prefix = "Product" + str(entry["number"])
    return (compile_model(prefix + "Request", request_schema(entry)),
            compile_model(prefix + "Response", entry["responseSchema"], response=True))
