"""Fixed directory contracts for separately reviewed/collected data products.

These are not labelled available until a source has been validated. Registered
query handlers provide the controlled publishing path, not invented data.
"""
from datetime import datetime, timezone
import hashlib
import json

from .errors import APIError
from .catalog_source import reference_catalog

NUMBERS = set(range(1,301))
REFERENCE = reference_catalog()["operations"]
OPERATIONS = []
for entry in REFERENCE:
    if entry["number"] not in NUMBERS:
        continue
    # Unpublished directory records have no executable model. Compiling all
    # 300 schemas here duplicates native models and costs substantial memory.
    OPERATIONS.append(dict(id=entry["operationId"], name=entry["title"], path=entry["path"],
        upstream="findata", source_path="/products/query/"+entry["id"], mapper="reviewed_"+entry["id"],
        method=entry["method"], request=None, row=None,
        paginated="totalCount" in entry["responseSchema"].get("properties",{}), coverage="source_pending",
        description="已完成契约及审核发布链路；原生数据或算法口径尚待验收。仅返回有来源授权、字段单位、方法和审核记录的有效完整查询产物；未采集窗口返回50301。"))


def source_params(op, request):
    if not op.mapper.startswith("reviewed_"):
        return None
    return {"query":json.dumps(request.model_dump(mode="json",exclude_none=True), ensure_ascii=False,sort_keys=True,separators=(",",":"))}


def map_response(op, request, body):
    if not op.mapper.startswith("reviewed_"):
        return None
    try:
        api_id = op.mapper.removeprefix("reviewed_")
        query = request.model_dump(mode="json",exclude_none=True)
        query.pop("pageNum",None)
        query.pop("pageSize",None)
        encoded=json.dumps(query,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)
        digest=hashlib.sha256(encoded.encode()).hexdigest()
        expiry=datetime.fromisoformat(body["expiresAt"].replace("Z","+00:00"))
        if body["source"]!="reviewed_product" or body["apiId"]!=api_id or body["selectorHash"]!=digest or not body["revision"]:
            raise ValueError("product identity mismatch")
        if expiry.tzinfo is None or expiry<=datetime.now(timezone.utc):
            raise ValueError("expired product")
        result=op.response.model_validate(body["response"]).model_dump(mode="json",exclude_none=True)
        if result.get("code")!=0 or "data" not in result:
            raise ValueError("invalid product")
        if op.paginated:
            page=getattr(request,"pageNum",1)
            size=getattr(request,"pageSize",100)
            if result.get("pageNum")!=page or result.get("pageSize")!=size or not isinstance(result.get("totalCount"),int):
                raise ValueError("product pagination mismatch")
            expected=min(size,max(0,result["totalCount"]-(page-1)*size))
            if not isinstance(result["data"],list) or len(result["data"])!=expected:
                raise ValueError("product pagination is incomplete")
        return result
    except (ValueError,KeyError,TypeError,AttributeError) as exc:
        raise APIError(503,50302,"数据产品校验未通过") from exc


def project(mapper,row):
    return None
