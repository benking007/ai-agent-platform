"""CPU-isolated, authenticated ECharts SVG→PNG rendering; no remote assets."""
import base64
import json
from pydantic import Field, model_validator
from .contracts import RequestModel,Row
from .errors import APIError


class ChartRequest(RequestModel):
    options:str=Field(min_length=2,max_length=180000)
    @model_validator(mode="after")
    def json_options(self):
        if len(self.options.encode('utf-8'))>180000:raise ValueError('chart options exceed byte budget')
        if not isinstance(json.loads(self.options),dict):
            raise ValueError("options must encode an object")
        return self


class ComponentRequest(ChartRequest):
    id:str=Field(pattern=r"^nex-(line|bar|line-bar|pie|scatter|candlestick)$")


class ChartResponse(Row):
    code:int
    message:str
    data:str


OPERATIONS=[dict(id="generate_chart",name="echarts转图片Base64(标准)",path="/generate-chart",upstream="chart",
    source_path="/chart/standard",mapper="chart_standard",request=ChartRequest,row=None,response_model=ChartResponse,
    paginated=False,coverage="partial",description="ECharts 6 JSON配置离线渲染1200×700 PNG，返回Base64。禁用动画、远程图片与可执行配置，单图5秒，worker V8老生代堆上限128MB；进程总内存由部署容器另行限制。"),
    dict(id="generate_nex_chart",name="echarts转图片Base64(组件)",path="/generate-nex-chart",upstream="chart",
    source_path="/chart/component",mapper="chart_component",request=ComponentRequest,row=None,response_model=ChartResponse,
    paginated=False,coverage="partial",description="支持nex-line/bar/line-bar/pie/scatter/candlestick组件ID的ECharts JSON离线PNG渲染；不假定第三方未公开组件实现。")]


def source_params(op,request):
    return request.model_dump(mode="json") if op.mapper.startswith("chart_") else None


def map_response(op,request,body):
    if not op.mapper.startswith("chart_"):
        return None
    try:
        if body.get("source")!="echarts_ssr_v1" or body.get("code")!=0:
            raise ValueError("invalid chart producer")
        binary=base64.b64decode(body["data"],validate=True)
        if not binary.startswith(b"\x89PNG\r\n\x1a\n") or len(binary)>2000000:
            raise ValueError("invalid PNG")
        return dict(code=0,message="ok",data=body["data"])
    except (ValueError,KeyError,TypeError,AttributeError) as exc:
        raise APIError(503,50302,"图表服务返回校验未通过") from exc


def project(mapper,row):return None
