#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
芯片半导体龙头池价格更新脚本
从腾讯行情接口获取实时价格，更新 leaders_pool_semiconductor.md 文件
"""

import re
import requests
import json
from datetime import datetime
from typing import List, Dict, Tuple
import sys
import os

def parse_qq_quote(text: str) -> List[Dict]:
    """解析腾讯行情接口返回的数据"""
    # 格式示例: v_sh600089="1~特变电工~600089~27.58~27.89~27.90~897060~398926~498053~..."
    pattern = r'v_(sh|sz)(\d+)=\"([^\"]+)\"'
    matches = re.findall(pattern, text)
    
    results = []
    for market, code, data in matches:
        fields = data.split('~')
        if len(fields) < 40:
            continue
            
        symbol = f'{market}{code}'
        name = fields[1]
        code_full = code
        last = float(fields[3]) if fields[3] else 0.0  # 现价
        prev_close = float(fields[4]) if fields[4] else 0.0  # 昨收
        change = last - prev_close
        change_percent = change / prev_close * 100 if prev_close != 0 else 0.0
        volume = int(fields[6]) if fields[6] else 0  # 成交量(手)
        high = float(fields[33]) if fields[33] and fields[33] != '' else last  # 最高
        low = float(fields[34]) if fields[34] and fields[34] != '' else last   # 最低
        
        results.append({
            'symbol': symbol,
            'code': code_full,
            'name': name,
            'last': round(last, 2),
            'prev_close': round(prev_close, 2),
            'change': round(change, 2),
            'change_percent': round(change_percent, 2),
            'volume': volume,
            'market': market.upper(),
            'high': round(high, 2),
            'low': round(low, 2)
        })
    
    return results

def fetch_prices(symbols: List[str], batch_size: int = 30) -> Dict[str, Dict]:
    """批量获取股票价格，腾讯接口单次最多约60个"""
    all_prices = {}
    
    for i in range(0, len(symbols), batch_size):
        batch = symbols[i:i+batch_size]
        qq_symbols = ','.join([s.lower() for s in batch])
        url = f'http://qt.gtimg.cn/q={qq_symbols}'
        
        try:
            resp = requests.get(url, timeout=15)
            quotes = parse_qq_quote(resp.text)
            
            for quote in quotes:
                # 统一使用代码作为key，去掉市场前缀
                code = quote['code']
                all_prices[code] = quote
            
            print(f"  批次 {i//batch_size + 1}: 获取到 {len(quotes)}/{len(batch)} 只股票")
            
        except Exception as e:
            print(f"  批次 {i//batch_size + 1} 失败: {e}")
    
    return all_prices

def extract_stock_codes_from_md(md_file: str) -> List[str]:
    """从Markdown文件中提取股票代码"""
    codes = []
    seen = set()
    
    with open(md_file, 'r', encoding='utf-8') as f:
        content = f.read()
    
    # 匹配表格中的代码，格式如：600089.SH 或 600089
    patterns = [
        r'\|\s*(\d{6})\.S[ZH]\s*\|',  # 600089.SH
        r'\|\s*(\d{6})\s*\|',         # 600089
        r'代码\s*\|\s*名称',  # 表头后的第一个代码
    ]
    
    # 简单按行处理
    lines = content.split('\n')
    in_table = False
    for line in lines:
        line = line.strip()
        if line.startswith('|') and '代码' in line and '名称' in line:
            in_table = True
            continue
        
        if in_table and line.startswith('|'):
            # 解析表格行
            parts = [p.strip() for p in line.split('|') if p.strip()]
            if len(parts) >= 2:
                code_cell = parts[0]
                # 提取纯数字代码
                match = re.search(r'(\d{6})', code_cell)
                if match:
                    code = match.group(1)
                    if code not in seen:
                        codes.append(code)
                        seen.add(code)
        
        elif line.startswith('#'):
            # 新的章节开始，可能结束表格
            in_table = False
    
    return codes

def update_markdown_file(md_file: str, prices: Dict[str, Dict]) -> Tuple[bool, str]:
    """更新Markdown文件中的价格信息"""
    with open(md_file, 'r', encoding='utf-8') as f:
        lines = f.readlines()
    
    updated = False
    updated_lines = []
    
    i = 0
    while i < len(lines):
        line = lines[i].rstrip('\n')
        
        # 检查是否为表格行且包含股票代码
        if line.startswith('|') and '待获取' in line:
            # 尝试提取代码
            parts = [p.strip() for p in line.split('|') if p.strip()]
            if len(parts) >= 1:
                code_cell = parts[0]
                match = re.search(r'(\d{6})', code_cell)
                if match:
                    code = match.group(1)
                    
                    if code in prices:
                        price_data = prices[code]
                        
                        # 更新价格相关字段
                        # 假设表格结构：代码 | 名称 | ... | 当前价 | 涨跌 | 市值 | PE | 跟踪状态 | 上次更新
                        if len(parts) >= 9:  # 至少有9列
                            # 更新当前价、涨跌、上次更新
                            parts[4] = str(price_data['last'])  # 当前价
                            parts[5] = f"{price_data['change_percent']:.2f}%"  # 涨跌
                            parts[8] = datetime.now().strftime('%Y-%m-%d %H:%M')  # 上次更新
                            
                            # 重新构建行
                            updated_line = '| ' + ' | '.join(parts) + ' |'
                            updated_lines.append(updated_line)
                            updated = True
                            
                            print(f"  更新: {code} {price_data['name']} -> {price_data['last']} ({price_data['change_percent']:.2f}%)")
                        else:
                            updated_lines.append(line)
                    else:
                        updated_lines.append(line)
                else:
                    updated_lines.append(line)
            else:
                updated_lines.append(line)
        else:
            updated_lines.append(line)
        
        i += 1
    
    if updated:
        # 在文件开头添加更新记录
        timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        update_note = f"\n<!-- 最后更新: {timestamp} 更新了 {len(prices)} 只股票价格 -->\n"
        
        # 检查是否已有更新注释，更新它
        for j in range(min(5, len(updated_lines))):
            if '<!-- 最后更新:' in updated_lines[j]:
                updated_lines[j] = update_note.strip()
                break
        else:
            # 没有找到，添加到开头
            updated_lines.insert(0, update_note)
        
        # 写回文件
        with open(md_file, 'w', encoding='utf-8') as f:
            f.write('\n'.join(updated_lines))
        
        return True, f"更新了 {len(prices)} 只股票价格"
    
    return False, "未找到需要更新的股票"

def main():
    """主函数"""
    print("=== 芯片半导体龙头池价格更新 ===")
    
    # 文件路径
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    md_file = os.path.join(base_dir, 'leaders_pool_semiconductor.md')
    
    if not os.path.exists(md_file):
        print(f"错误: 文件不存在 {md_file}")
        return
    
    print(f"1. 从 {md_file} 提取股票代码...")
    codes = extract_stock_codes_from_md(md_file)
    print(f"   找到 {len(codes)} 只股票")
    
    if not codes:
        print("错误: 未找到股票代码")
        return
    
    # 转换为腾讯接口格式（添加市场前缀）
    # 简单规则：6开头为sh，0/3开头为sz
    symbols = []
    for code in codes[:50]:  # 先测试前50只
        if code.startswith('6'):
            symbols.append(f'sh{code}')
        elif code.startswith('0') or code.startswith('3'):
            symbols.append(f'sz{code}')
        else:
            print(f"  跳过未知代码: {code}")
    
    print(f"2. 获取 {len(symbols)} 只股票实时价格...")
    prices = fetch_prices(symbols)
    print(f"   成功获取 {len(prices)} 只股票价格")
    
    print("3. 更新Markdown文件...")
    success, message = update_markdown_file(md_file, prices)
    
    if success:
        print(f"✓ {message}")
        
        # 显示部分更新结果
        print("\n部分更新结果:")
        sample_codes = list(prices.keys())[:10]
        for code in sample_codes:
            p = prices[code]
            print(f"  {code} {p['name']}: {p['last']} ({p['change_percent']:.2f}%)")
    else:
        print(f"✗ {message}")

if __name__ == '__main__':
    main()