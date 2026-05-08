"""根路径首页 (/) + /static 静态资源挂载。

不同于其它 *_routes.py 文件 export `router`：本模块 export `attach_index_routes(
app, *, static_dir, fin_data_token)`，原因有两点：
* `/static` 走 `app.mount(..., StaticFiles(...))`，这是 app 级 mount，不是
  router 能表达的；用 router 强行包一层会破坏 prefix 语义。
* 首页要在 HTML 头注入运行期 FIN_DATA_TOKEN（让前端 fetch 自动带 header）。
  Token 是 query_api 装载阶段才确定的值，把它从调用方传进来比让本模块去
  反过来 import query_api 干净（避免循环）。

static_dir 缺失时整个函数 no-op：fin-data 也可以仅作纯 API 跑、不带 UI。
"""

from __future__ import annotations

import json
import os

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

# HTML 入口禁止缓存（保证浏览器每次拿到最新 HTML，但 HTML 内引用的 CSS/JS
# 带版本号，可以继续被 CDN/浏览器长缓存）
_NO_CACHE_HEADERS = {
    "Cache-Control": "no-cache, no-store, must-revalidate",
    "Pragma": "no-cache",
    "Expires": "0",
}


def attach_index_routes(
    app: FastAPI,
    *,
    static_dir: str,
    fin_data_token: str,
) -> bool:
    """把 / 与 /static mount 挂到 app。返回是否真的挂上（static_dir 存在时 True）。"""
    if not os.path.isdir(static_dir):
        return False

    app.mount("/static", StaticFiles(directory=static_dir), name="static")

    @app.get("/")
    def serve_index(request: Request):
        """注入 window.FIN_DATA_TOKEN + 一段 fetch shim，让前端 XHR 自动
        带 X-Fin-Data-Token header。来自 localhost 时 token 字段也注入
        （即使本机跑也方便调试），但实际请求走 localhost 仍免 token。"""
        new_index = os.path.join(static_dir, "new_index.html")
        if not os.path.isfile(new_index):
            return JSONResponse({"error": "new_index.html missing"}, 404)
        try:
            html = open(new_index, "r", encoding="utf-8").read()
        except OSError as e:
            return JSONResponse({"error": str(e)}, 500)
        inject = (
            f"<script>window.FIN_DATA_TOKEN={json.dumps(fin_data_token)};"
            "(function(){const f=window.fetch;window.fetch=function(input,init){"
            "init=init||{};const url=typeof input==='string'?input:(input&&input.url)||'';"
            "if(url.indexOf('/api/')===0||url.indexOf('/flash')===0||"
            "url.indexOf(location.origin+'/api/')===0||url.indexOf(location.origin+'/flash')===0){"
            "const h=new Headers(init.headers||{});if(!h.has('X-Fin-Data-Token'))h.set('X-Fin-Data-Token',window.FIN_DATA_TOKEN);"
            "init.headers=h;init.credentials=init.credentials||'same-origin';}"
            "return f.call(this,input,init);};})();"
            "</script>"
        )
        if "</head>" in html:
            html = html.replace("</head>", inject + "</head>", 1)
        else:
            html = inject + html
        return HTMLResponse(html, headers=_NO_CACHE_HEADERS)

    return True
