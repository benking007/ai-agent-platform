#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
金十数据查询 CLI 工具

提供命令行方式查询金十数据的快讯、文章和行情。

用法示例：
  # 查看可用日期
  python3 query_jin10.py dates

  # 查看指定日期快讯
  python3 query_jin10.py list 2026-03-29

  # 搜索快讯（关键词）
  python3 query_jin10.py search 黄金 --limit 10

  # 获取最新快讯
  python3 query_jin10.py latest --limit 20

  # 查询实时行情
  python3 query_jin10.py quote XAUUSD
  python3 query_jin10.py quote XAUUSD,XAGUSD,USOIL

  # 搜索相关文章
  python3 query_jin10.py news 美联储 --limit 5

  # 获取文章详情（注意：文章ID必须是字符串）
  python3 query_jin10.py article 214844
"""

import argparse
import json
import sys
from typing import Any

# 导入金十数据handlers
try:
    from clients.sources import get_source_handlers
except ImportError:
    print("错误: 无法导入fin-data sources模块", file=sys.stderr)
    print("请确保在fin-data目录下运行: cd ~/.openclaw/extensions/fin-data && python3 query_jin10.py ...", file=sys.stderr)
    sys.exit(1)


def get_handlers():
    """获取金十数据handlers"""
    try:
        return get_source_handlers('jin10')
    except KeyError:
        print("错误: 金十数据源未注册", file=sys.stderr)
        print("请检查 sources.py 中是否已注册 SOURCE_JIN10", file=sys.stderr)
        sys.exit(1)


# ========== 命令函数 ==========

def cmd_dates(args: argparse.Namespace) -> int:
    """显示可用日期列表"""
    h = get_handlers()
    dates = h['list_dates']()
    output = {
        "source": "jin10",
        "dates": dates,
        "count": len(dates)
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    """按日期列出快讯"""
    h = get_handlers()
    items = h['list_by_date'](args.date)
    # 支持limit参数
    if hasattr(args, 'limit') and args.limit and len(items) > args.limit:
        items = items[:args.limit]
    output = {
        "source": "jin10",
        "date": args.date,
        "count": len(items),
        "items": items
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    """搜索快讯（关键词）"""
    h = get_handlers()
    items = h['search'](args.keyword, limit=args.limit)
    output = {
        "source": "jin10",
        "keyword": args.keyword,
        "count": len(items),
        "items": items
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


def cmd_latest(args: argparse.Namespace) -> int:
    """获取最新快讯"""
    h = get_handlers()
    items = h['get_latest'](limit=args.limit)
    output = {
        "source": "jin10",
        "count": len(items),
        "items": items
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


def cmd_quote(args: argparse.Namespace) -> int:
    """查询实时行情"""
    h = get_handlers()
    codes = args.codes.split(',')
    
    if len(codes) == 1:
        # 单个品种
        data = h['get_quote'](codes[0])
        if 'error' in data:
            output = {"error": data['error'], "code": codes[0]}
        else:
            output = {
                "code": data.get('code'),
                "name": data.get('name'),
                "close": data.get('close'),
                "open": data.get('open'),
                "high": data.get('high'),
                "low": data.get('low'),
                "volume": data.get('volume'),
                "ups_price": data.get('ups_price'),
                "ups_percent": data.get('ups_percent'),
                "time": data.get('time')
            }
    else:
        # 多个品种
        quotes = h['get_multiple_quotes'](codes)
        output = {
            "source": "jin10",
            "quotes": quotes
        }
    
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


def cmd_news(args: argparse.Namespace) -> int:
    """搜索文章（深度分析）"""
    # 注意：标准handlers中可能没有search_news，需要直接访问client
    try:
        h = get_handlers()
        if 'search_news' in h:
            items = h['search_news'](args.keyword, offset=0)
        else:
            raise KeyError("search_news not in handlers")
    except (KeyError, AttributeError):
        # 如果handlers不支持search_news，从client直接调用
        try:
            from clients.jin10_handler import get_jin10_client
            client = get_jin10_client()
            items = client.search_news(args.keyword, offset=0)
        except Exception as e:
            print(json.dumps({"error": f"无法搜索文章: {e}"}, ensure_ascii=False))
            return 1
    
    if args.limit and args.limit < len(items):
        items = items[:args.limit]
    
    output = {
        "source": "jin10",
        "keyword": args.keyword,
        "count": len(items),
        "items": items
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


def cmd_article(args: argparse.Namespace) -> int:
    """获取文章详情（暂时不可用）"""
    output = {
        "error": "article命令暂时不可用",
        "reason": "金十MCP的get_news工具存在参数传递限制，正在修复中",
        "id": args.id,
        "alternatives": [
            "使用news命令搜索文章获取列表",
            "通过HTTP API访问fin-data的前端页面",
            "使用完整的Python客户端: from jin10_client import Jin10MCPClient"
        ]
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(
        description="金十数据查询 CLI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例：
  %(prog)s dates                          # 查看可用日期
  %(prog)s list 2026-03-29               # 查看今日快讯
  %(prog)s search 黄金 --limit 10        # 搜索黄金相关快讯
  %(prog)s latest --limit 20             # 获取最新20条快讯
  %(prog)s quote XAUUSD                  # 查询黄金价格
  %(prog)s quote XAUUSD,XAGUSD,USOIL    # 批量查询行情
  %(prog)s news 美联储 --limit 5         # 搜索美联储相关文章
  %(prog)s article 214844               # 获取文章详情
"""
    )
    
    sub = ap.add_subparsers(dest="cmd", required=True, help="可用命令")
    
    # dates
    p_dates = sub.add_parser("dates", help="查看可用日期列表")
    p_dates.set_defaults(fn=cmd_dates)
    
    # list
    p_list = sub.add_parser("list", help="按日期列出快讯")
    p_list.add_argument("date", help="日期 YYYY-MM-DD")
    p_list.add_argument("--limit", type=int, default=100, help="最多返回条数，默认100")
    p_list.set_defaults(fn=cmd_list)
    
    # search
    p_search = sub.add_parser("search", help="搜索快讯（关键词）")
    p_search.add_argument("keyword", help="搜索关键词")
    p_search.add_argument("--limit", type=int, default=50, help="最多返回条数，默认50")
    p_search.set_defaults(fn=cmd_search)
    
    # latest
    p_latest = sub.add_parser("latest", help="获取最新快讯")
    p_latest.add_argument("--limit", type=int, default=20, help="最多返回条数，默认20")
    p_latest.set_defaults(fn=cmd_latest)
    
    # quote
    p_quote = sub.add_parser("quote", help="查询实时行情")
    p_quote.add_argument("codes", help="品种代码，逗号分隔，如 XAUUSD,XAGUSD,USOIL")
    p_quote.set_defaults(fn=cmd_quote)
    
    # news
    p_news = sub.add_parser("news", help="搜索文章（深度分析）")
    p_news.add_argument("keyword", help="搜索关键词")
    p_news.add_argument("--limit", type=int, default=10, help="最多返回条数，默认10")
    p_news.set_defaults(fn=cmd_news)
    
    # article
    p_article = sub.add_parser("article", help="获取文章详情")
    p_article.add_argument("id", help="文章ID（字符串）")
    p_article.set_defaults(fn=cmd_article)
    
    args = ap.parse_args()
    
    try:
        return args.fn(args)
    except KeyboardInterrupt:
        print("\n中断", file=sys.stderr)
        return 130
    except Exception as e:
        print(f"错误: {e}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
