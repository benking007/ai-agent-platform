#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
金十数据MCP客户端（轻量级）
直接封装mcporter调用，供fin-data的sources.py使用
"""

import json
import shutil
import subprocess
import tempfile
import time
import os
from datetime import datetime, timedelta
from typing import Dict, List, Any

# 尝试导入requests用于HTTP调用（用于article等功能）
try:
    import requests
    HAS_REQUESTS = True
except ImportError:
    HAS_REQUESTS = False


def _find_mcporter() -> str:
    """查找 mcporter 可执行文件路径，优先使用环境变量 MCPORTER_PATH"""
    env_path = os.environ.get("MCPORTER_PATH")
    if env_path and os.path.isfile(env_path):
        return env_path
    found = shutil.which("mcporter")
    if found:
        return found
    # 常见安装位置回退
    for candidate in [
        os.path.expanduser("~/.local/bin/mcporter"),
        "/usr/local/bin/mcporter",
    ]:
        if os.path.isfile(candidate):
            return candidate
    return "mcporter"  # 最终回退，依赖 PATH


class Jin10MCPClient:
    """轻量级金十MCP客户端"""

    def __init__(self):
        self.mcporter = _find_mcporter()
        self.config = os.environ.get(
            "MCPORTER_CONFIG",
            os.path.expanduser("~/.config/mcporter/config.json"),
        )

    def _call(self, tool: str, params: Dict[str, Any]) -> Dict:
        """调用MCP工具（使用临时文件避免管道缓冲区限制）"""
        # 构建参数列表（避免 shell 注入）
        param_parts = []
        for k, v in params.items():
            if isinstance(v, str):
                param_parts.append(f'{k}:"{v}"')
            else:
                param_parts.append(f"{k}:{v}")

        cmd_args = [
            self.mcporter, "call", tool,
            *param_parts,
            "--config", self.config,
        ]

        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", suffix=".json", delete=False
            ) as tmp:
                tmp_path = tmp.name

            with open(tmp_path, "w") as out_f:
                result = subprocess.run(
                    cmd_args, stdout=out_f, stderr=subprocess.STDOUT, timeout=30
                )

            with open(tmp_path, "r", encoding="utf-8", errors="ignore") as f:
                output = f.read()

            if result.returncode != 0:
                raise Exception(f"MCP调用失败: {output}")

            return json.loads(output)

        except subprocess.TimeoutExpired:
            raise Exception("MCP调用超时")
        except json.JSONDecodeError as e:
            return {"status": 500, "message": f"MCP返回非JSON: {e}", "data": None}
        except Exception as e:
            return {"status": 500, "message": str(e), "data": None}
        finally:
            if tmp_path and os.path.exists(tmp_path):
                os.unlink(tmp_path)
    
    def _http_call(self, tool: str, params: Dict[str, Any]) -> Dict:
        """通过HTTP直接调用MCP服务器（用于绕过mcporter CLI限制）"""
        if not HAS_REQUESTS:
            raise Exception("需要安装requests库: pip install requests")
        
        # 从配置文件读取token
        try:
            with open(os.path.expanduser(self.CONFIG)) as f:
                config = json.load(f)
            token = config.get("mcpServers", {}).get("jin10", {}).get("headers", {}).get("Authorization", "").replace("Bearer ", "")
        except Exception as e:
            return {"status": 500, "message": f"无法读取配置文件: {e}", "data": None}
        
        if not token:
            return {"status": 500, "message": "未找到Authorization token", "data": None}
        
        MCP_SERVER = "https://mcp.jin10.com/mcp"
        
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": f"jin10.{tool}",
                "arguments": params
            }
        }
        
        try:
            resp = requests.post(
                MCP_SERVER,
                json=payload,
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                timeout=30
            )
            resp.raise_for_status()
            result = resp.json()
            
            if "result" in result:
                content = result["result"].get("content", {})
                # 如果content是字符串，尝试解析JSON
                if isinstance(content, str):
                    try:
                        content = json.loads(content)
                    except:
                        pass
                return {"status": 200, "data": content}
            else:
                return {"status": 500, "message": result.get("error", {}).get("message", "未知错误"), "data": None}
        except Exception as e:
            return {"status": 500, "message": str(e), "data": None}
    
    def get_quote(self, code: str) -> Dict:
        """获取行情"""
        resp = self._call("jin10.get_quote", {"code": code})
        if resp.get("status") == 200:
            return resp.get("data", {})
        return {"error": resp.get("message", "未知错误")}
    
    def list_flash(self, offset: int = 0) -> List[Dict]:
        """获取快讯列表"""
        resp = self._call("jin10.list_flash", {"offset": offset})
        if resp.get("status") == 200:
            return resp.get("data", {}).get("list", [])
        return []
    
    def search_flash(self, keyword: str) -> List[Dict]:
        """搜索快讯"""
        resp = self._call("jin10.search_flash", {"keyword": keyword})
        if resp.get("status") == 200:
            return resp.get("data", {}).get("list", [])
        return []
    
    def list_news(self, offset: int = 0) -> List[Dict]:
        """获取文章列表"""
        resp = self._call("jin10.list_news", {"offset": offset})
        if resp.get("status") == 200:
            return resp.get("data", {}).get("list", [])
        return []
    
    def get_news(self, news_id: str) -> Dict:
        """获取文章详情（ID必须是字符串）"""
        # 使用HTTP调用绕过mcporter CLI对数字字符串的限制
        resp = self._http_call("get_news", {"id": news_id})
        if resp.get("status") == 200:
            return resp.get("data", {})
        return {"error": resp.get("message", "未知错误")}
    
    def search_news(self, keyword: str, offset: int = 0) -> List[Dict]:
        """搜索文章"""
        resp = self._call("jin10.search_news", {"keyword": keyword, "offset": offset})
        if resp.get("status") == 200:
            return resp.get("data", {}).get("list", [])
        return []
    
    def get_flash_by_date(self, date: str) -> List[Dict]:
        """
        获取指定日期的快讯（通过过滤时间）
        注意：金十数据没有按日期查询接口，这里获取最新快讯然后过滤
        """
        # 获取足够多的快讯（最多500条）
        all_flash = []
        offset = 0
        max_items = 500
        
        while len(all_flash) < max_items:
            items = self.list_flash(offset)
            if not items:
                break
            
            all_flash.extend(items)
            
            if len(items) < 20:  # 每页默认20条，如果少于20说明没有更多了
                break
            
            offset = len(all_flash)
            time.sleep(1)
        
        # 过滤指定日期
        target_date = datetime.strptime(date, "%Y-%m-%d").date()
        result = []
        
        for item in all_flash:
            try:
                # 金十时间格式: "2026-03-29T14:36:58+08:00"
                time_str = item["time"]
                dt = datetime.fromisoformat(time_str.replace("Z", "+00:00"))
                if dt.date() == target_date:
                    result.append(item)
            except:
                continue
        
        return result


# 单例实例，避免重复创建
_client_instance = None

def get_jin10_client() -> Jin10MCPClient:
    """获取金十客户端单例"""
    global _client_instance
    if _client_instance is None:
        _client_instance = Jin10MCPClient()
    return _client_instance


# 供sources.py使用的handlers工厂
def jin10_handlers():
    """返回金十数据源的handlers字典，兼容fin-data接口规范"""
    client = get_jin10_client()
    
    def list_dates() -> List[str]:
        """
        返回可用的日期列表。
        金十数据不支持按日期查询，这里返回最近7天的日期
        """
        dates = []
        today = datetime.now().date()
        for i in range(7):
            d = today - timedelta(days=i)
            dates.append(d.strftime("%Y-%m-%d"))
        return dates
    
    def list_by_date(date: str) -> List[Dict]:
        """获取指定日期的快讯列表"""
        return client.get_flash_by_date(date)
    
    def list_by_date_range(start: str, end: str) -> List[Dict]:
        """获取日期范围内的快讯"""
        start_dt = datetime.strptime(start, "%Y-%m-%d").date()
        end_dt = datetime.strptime(end, "%Y-%m-%d").date()
        
        all_flash = []
        current = start_dt
        while current <= end_dt:
            date_str = current.strftime("%Y-%m-%d")
            items = client.get_flash_by_date(date_str)
            all_flash.extend(items)
            current += timedelta(days=1)
        
        return all_flash
    
    def list_premarket(date: str) -> List[Dict]:
        """盘前快讯（返回当天9:30之前的快讯）"""
        # 简化实现：返回当天的所有快讯（不精确过滤）
        return client.get_flash_by_date(date)
    
    def search(keyword: str, limit: int = 100) -> List[Dict]:
        """搜索快讯（按关键词）"""
        results = client.search_flash(keyword)
        return results[:limit] if limit else results
    
    def get_latest(limit: int = 20) -> List[Dict]:
        """获取最新快讯"""
        # 获取最新快讯，通过多次调用list_flash累计
        all_items = []
        offset = 0
        
        while len(all_items) < limit:
            items = client.list_flash(offset)
            if not items:
                break
            
            # 去重（基于url）
            for item in items:
                if not any(existing["url"] == item["url"] for existing in all_items):
                    all_items.append(item)
            
            if len(items) < 20:
                break
            
            offset += len(items)
            time.sleep(0.5)
        
        return all_items[:limit]
    
    def get_by_id(item_id: int) -> Dict:
        """
        根据ID获取快讯详情。
        注意：金十快讯的ID是从URL提取的，但MCP的get_news需要文章ID（与快讯不同）
        快讯没有单独的详情接口，这里返回占位符
        """
        # 金十快讯没有单独的详情查询，返回空或错误
        return {"error": "金十快讯不支持按ID查询详情"}
    
    def count_by_date(date: str) -> int:
        """统计指定日期的快讯数量"""
        items = client.get_flash_by_date(date)
        return len(items)
    
    # 行情相关（独立于快讯）
    def get_quotes(codes: List[str]) -> Dict[str, Dict]:
        """批量获取行情"""
        result = {}
        for code in codes:
            result[code] = client.get_quote(code)
            time.sleep(0.5)  # 避免频率过高
        return result
    
    def get_quote_by_code(code: str) -> Dict:
        """获取单个品种行情"""
        return client.get_quote(code)
    
    return {
        # 标准接口
        "list_dates": list_dates,
        "list_by_date": list_by_date,
        "list_by_date_range": list_by_date_range,
        "list_by_date_or_range": lambda date=None, start=None, end=None: (
            list_by_date(date) if date else (
                list_by_date_range(start, end) if start and end else []
            )
        ),
        "list_premarket": list_premarket,
        "search": search,
        "get_latest": get_latest,
        "get_by_id": get_by_id,
        "count_by_date": count_by_date,
        
        # 扩展接口（行情）
        "get_quote": get_quote_by_code,
        "get_multiple_quotes": get_quotes,
    }
