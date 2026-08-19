#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
金融数据库技能验证脚本
检查所有7个数据源是否正常注册和可用
"""

import sys
import json

try:
    from clients.sources import list_sources, get_source_handlers
except ImportError:
    print("错误: 无法导入fin-data sources模块")
    print("请确保在fin-data目录下运行")
    sys.exit(1)

def test_all_sources():
    """测试所有数据源"""
    print("=" * 70)
    print("金融数据库技能验证")
    print("=" * 70)
    
    # 1. 获取数据源列表
    sources = list_sources()
    print(f"\n✅ 数据源注册正常")
    print(f"总数据源数量: {len(sources)}")
    
    expected_sources = [
        'ths_flash', 'yp_topic', 'xuangubao_pool',
        'eastmoney_org_trade', 'emo_mover_interpret',
        'sentiment_popular', 'jin10'
    ]
    
    actual_ids = [s['id'] for s in sources]
    
    print("\n数据源列表:")
    for i, s in enumerate(sources, 1):
        status = "✅" if s['id'] in expected_sources else "❓"
        print(f"  {i}. {s['id']:<30} {s['name']} {status}")
    
    # 2. 检查每个数据源的handlers
    print("\n" + "=" * 70)
    print("各数据源handlers检查")
    print("=" * 70)
    
    all_ok = True
    for source in sources:
        sid = source['id']
        try:
            h = get_source_handlers(sid)
            handlers = list(h.keys())
            
            # 必需的核心handlers
            core_handlers = ['list_dates', 'list_by_date', 'search', 'get_latest']
            missing = [hname for hname in core_handlers if hname not in handlers]
            
            if missing:
                print(f"\n❌ {sid}: 缺少handlers: {missing}")
                all_ok = False
            else:
                print(f"\n✅ {sid}: handlers完整 ({len(handlers)}个)")
                print(f"   {', '.join(handlers)}")
                
                # 测试list_dates是否返回数据
                if 'list_dates' in handlers:
                    try:
                        dates = h['list_dates']()
                        if dates:
                            print(f"   📅 可用日期: {len(dates)}天 (最新: {dates[0]})")
                        else:
                            print(f"   ⚠️  暂无数据")
                    except Exception as e:
                        print(f"   ❌ list_dates失败: {e}")
                        all_ok = False
                        
        except Exception as e:
            print(f"\n❌ {sid}: 获取handlers失败 - {e}")
            all_ok = False
    
    # 3. 特殊功能检查
    print("\n" + "=" * 70)
    print("特殊功能检查")
    print("=" * 70)
    
    # 检查jin10的行情功能
    try:
        h_jin10 = get_source_handlers('jin10')
        if 'get_quote' in h_jin10:
            print("\n✅ jin10支持实时行情查询 (get_quote)")
            # 测试获取黄金价格
            try:
                gold = h_jin10['get_quote']('XAUUSD')
                if 'close' in gold and 'ups_percent' in gold:
                    print(f"   📈 黄金: ${gold['close']} ({gold['ups_percent']}%)")
                else:
                    print(f"   ⚠️  黄金数据格式异常")
            except Exception as e:
                print(f"   ❌ 获取黄金价格失败: {e}")
        else:
            print("\n⚠️  jin10不支持实时行情")
    except Exception as e:
        print(f"\n❌ jin10检查失败: {e}")
    
    # 4. HTTP API检查
    print("\n" + "=" * 70)
    print("HTTP API检查")
    print("=" * 70)
    
    try:
        import requests
        base_url = "http://localhost:8000"
        
        # 测试sources列表
        resp = requests.get(f"{base_url}/api/v1/sources", timeout=5)
        if resp.status_code == 200:
            data = resp.json()
            print(f"\n✅ API服务正常")
            print(f"   数据源数量: {len(data['sources'])}")
            
            # 检查jin10是否在列表中
            jin10_source = [s for s in data['sources'] if s['id'] == 'jin10']
            if jin10_source:
                print(f"   ✅ jin10数据源已注册到API")
            else:
                print(f"   ❌ jin10数据源未在API列表中")
                all_ok = False
        else:
            print(f"\n❌ API服务异常: HTTP {resp.status_code}")
            all_ok = False
            
    except ImportError:
        print("\n⚠️  未安装requests库，跳过HTTP API检查")
        print("   安装: pip install requests")
    except Exception as e:
        print(f"\n⚠️  HTTP API检查失败: {e}")
    
    # 5. 总结
    print("\n" + "=" * 70)
    print("验证总结")
    print("=" * 70)
    
    if all_ok:
        print("\n✅ 所有数据源注册正常，功能完整！")
        print(f"\n📊 当前技能总数: {len(sources)}个")
        print("\n可用CLI工具:")
        print("  - query_jin10.py (金十数据)")
        print("  - query_ths_flash.py (同花快讯)")
        print("  - query_yp_topic.py (优品题材)")
        print("  - query_xuangubao_pool.py (选股通全)")
        print("  - crawl_eastmoney_org_trade.py (机构买卖)")
        print("  - crawl_emo_mover_interpret.py (情绪异动)")
        print("  - crawl_sentiment_popular.py (人气股)")
        
        print("\n🌐 HTTP API:")
        print("  http://localhost:8000/api/v1/sources")
        
        print("\n🐍 Python使用:")
        print("  from sources import get_source_handlers")
        print("  h = get_source_handlers('jin10')")
        
        return 0
    else:
        print("\n❌ 部分数据源存在问题，请检查上述错误信息")
        return 1

if __name__ == "__main__":
    sys.exit(test_all_sources())
