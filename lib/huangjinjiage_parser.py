#!/usr/bin/env python3
"""
黄金价格网数据解析器
解析 http://res.huangjinjiage.com.cn/jin.js 的数据
"""

import json
import re
from datetime import datetime
from typing import Dict, List, Optional

class HuangjinjiageParser:
    """黄金价格网数据解析器"""
    
    def __init__(self):
        self.data_url = "http://res.huangjinjiage.com.cn/jin.js"
        
    def fetch_data(self) -> str:
        """获取原始数据"""
        import requests
        
        try:
            response = requests.get(self.data_url, timeout=10)
            response.encoding = 'utf-8'
            return response.text
        except Exception as e:
            raise Exception(f"获取数据失败: {str(e)}")
    
    def parse_js_data(self, js_text: str) -> Dict:
        """解析JavaScript格式的数据"""
        # 提取所有var hq_str_开头的变量
        pattern = r'var hq_str_([^=]+)="([^"]+)"'
        matches = re.findall(pattern, js_text)
        
        parsed_data = {}
        
        for key, value in matches:
            # 分割逗号分隔的值
            values = value.split(',')
            
            # 根据不同的产品类型解析
            product_info = self._parse_product(key, values)
            if product_info:
                parsed_data[key] = product_info
        
        return parsed_data
    
    def _parse_product(self, product_key: str, values: List[str]) -> Optional[Dict]:
        """解析具体产品数据"""
        
        # 产品类型映射（扩展版）
        product_map = {
            # 国际现货贵金属
            'hf_XAU': {'name': '伦敦金', 'unit': '美元/盎司', 'type': '现货黄金'},
            'hf_XAG': {'name': '伦敦银', 'unit': '美元/盎司', 'type': '现货白银'},
            'hf_XPT': {'name': '铂金', 'unit': '美元/盎司', 'type': '现货铂金'},
            'hf_XPD': {'name': '钯金', 'unit': '美元/盎司', 'type': '现货钯金'},
            
            # 国际期货贵金属
            'GC': {'name': '纽约黄金', 'unit': '美元/盎司', 'type': '期货黄金'},
            'SI': {'name': '纽约白银', 'unit': '美元/盎司', 'type': '期货白银'},
            
            # 国内延期交收
            'gds_AUTD': {'name': '黄金T+D', 'unit': '元/克', 'type': '延期交收'},
            'gds_AGTD': {'name': '白银T+D', 'unit': '元/千克', 'type': '延期交收'},
            
            # 国内现货（上海黄金交易所）
            'SGE_AU9999': {'name': 'Au9999', 'unit': '元/克', 'type': '现货黄金'},
            'SGE_AU9995': {'name': 'Au9995', 'unit': '元/克', 'type': '现货黄金'},
            'SGE_MAUTD': {'name': 'M黄金T+D', 'unit': '元/克', 'type': '延期交收'},
            'SGE_IAU99_99': {'name': 'I黄金9999', 'unit': '元/克', 'type': '现货黄金'},
            
            # 汇率
            'USDCNY': {'name': '美元兑人民币', 'unit': '元', 'type': '汇率'},
            
            # 其他大宗商品
            'hf_CL': {'name': '纽约原油', 'unit': '美元/桶', 'type': '原油期货'},
            'hf_OIL': {'name': '布伦特原油', 'unit': '美元/桶', 'type': '原油期货'},
        }
        
        if product_key not in product_map:
            return None
        
        product_info = product_map[product_key]
        
        try:
            # 根据不同的产品类型，字段位置可能不同
            if product_key in ['hf_XAU', 'hf_XAG']:
                # 伦敦金/银格式: 当前价,开盘价,最高价,最低价,买价,卖价,更新时间,昨收,昨结
                current_price = self._safe_float(values, 0)
                open_price = self._safe_float(values, 1)
                high_price = self._safe_float(values, 2)
                low_price = self._safe_float(values, 3)
                bid_price = self._safe_float(values, 4)  # 买价
                ask_price = self._safe_float(values, 5)  # 卖价
                update_time = values[6] if len(values) > 6 else None  # 时间在索引6
                last_close = self._safe_float(values, 7)  # 昨收在索引7
                settlement = self._safe_float(values, 8)  # 昨结在索引8
                prev_settlement = None
            else:
                # 其他产品格式可能不同
                current_price = self._safe_float(values, 0)
                open_price = None  # 其他产品可能没有开盘价
                high_price = self._safe_float(values, 2)
                low_price = self._safe_float(values, 3)
                bid_price = self._safe_float(values, 4)
                ask_price = self._safe_float(values, 5)
                update_time = values[6] if len(values) > 6 else None
                last_close = self._safe_float(values, 7)
                settlement = self._safe_float(values, 8)
                prev_settlement = None
            
            # 计算涨跌（如果有开盘价）
            change = None
            change_percent = None
            
            if current_price is not None and open_price is not None:
                change = current_price - open_price
                if open_price != 0:
                    change_percent = (change / open_price) * 100
            
            return {
                'product_key': product_key,
                'name': product_info['name'],
                'type': product_info['type'],
                'unit': product_info['unit'],
                'current_price': current_price,
                'open_price': open_price,
                'high_price': high_price,
                'low_price': low_price,
                'last_close': last_close,
                'bid_price': bid_price,
                'ask_price': ask_price,
                'update_time': update_time,
                'settlement': settlement,
                'prev_settlement': prev_settlement,
                'change': change,
                'change_percent': change_percent,
                'timestamp': datetime.now().isoformat()
            }
            
        except (ValueError, IndexError) as e:
            print(f"解析 {product_key} 数据时出错: {str(e)}")
            return None
    
    def _safe_float(self, values: List[str], index: int) -> Optional[float]:
        """安全地转换为浮点数"""
        if index < len(values) and values[index] and values[index] != '--' and values[index] != '':
            try:
                return float(values[index])
            except ValueError:
                return None
        return None
    
    def get_precious_metals(self) -> Dict:
        """获取贵金属数据"""
        try:
            # 获取原始数据
            js_text = self.fetch_data()
            
            # 解析数据
            all_data = self.parse_js_data(js_text)
            
            # 筛选贵金属数据（包括国内和国际）
            precious_metals = {}
            target_keys = [
                # 国际现货（主要）
                'hf_XAU', 'hf_XAG', 'hf_XPT', 'hf_XPD',
                # 国际期货
                'GC', 'SI',
                # 国内延期交收（主要国内产品）
                'gds_AUTD', 'gds_AGTD',
            ]
            
            for key in target_keys:
                if key in all_data:
                    precious_metals[key] = all_data[key]
            
            return {
                'success': True,
                'source': '黄金价格网',
                'data': precious_metals,
                'timestamp': datetime.now().isoformat(),
                'total_products': len(precious_metals)
            }
            
        except Exception as e:
            return {
                'success': False,
                'message': str(e),
                'source': '黄金价格网',
                'timestamp': datetime.now().isoformat()
            }
    
    def format_report(self, data: Dict) -> str:
        """格式化报告"""
        if not data.get('success'):
            return f"❌ 获取数据失败: {data.get('message', '未知错误')}"
        
        report_lines = []
        
        # 标题
        report_lines.append("=" * 70)
        report_lines.append("💰 贵金属行情报告 - 黄金价格网数据")
        report_lines.append(f"📅 生成时间: {datetime.fromisoformat(data['timestamp']).strftime('%Y-%m-%d %H:%M:%S')}")
        report_lines.append(f"📊 数据产品: {data.get('total_products', 0)} 种")
        report_lines.append("=" * 70)
        report_lines.append("")
        
        # 主要贵金属
        main_metals = ['hf_XAU', 'hf_XAG']  # 伦敦金和伦敦银
        
        for key in main_metals:
            if key in data.get('data', {}):
                metal = data['data'][key]
                report_lines.append(f"【{metal['name']} ({metal['type']})】")
                report_lines.append(f"  当前价格: {metal['current_price']} {metal['unit']}")
                report_lines.append(f"  开盘价格: {metal['open_price']} {metal['unit']}")
                
                if metal['change'] is not None:
                    change_symbol = "📈" if metal['change'] >= 0 else "📉"
                    change_color = "🟢" if metal['change'] >= 0 else "🔴"
                    report_lines.append(f"  今日涨跌: {change_color} {change_symbol} {metal['change']:+.2f} {metal['unit']}")
                    report_lines.append(f"  涨跌幅度: {change_color} {metal['change_percent']:+.2f}%")
                
                report_lines.append(f"  最高价格: {metal['high_price']} {metal['unit']}")
                report_lines.append(f"  最低价格: {metal['low_price']} {metal['unit']}")
                report_lines.append(f"  更新时间: {metal['update_time']}")
                report_lines.append("")
        
        # 其他贵金属
        other_metals = []
        for key, metal in data.get('data', {}).items():
            if key not in main_metals:
                other_metals.append(metal)
        
        if other_metals:
            report_lines.append("【其他贵金属】")
            for metal in other_metals:
                change = metal.get('change')
                if change is not None:
                    change_symbol = "↑" if change >= 0 else "↓"
                    report_lines.append(f"  {metal['name']}: {metal['current_price']} {metal['unit']} {change_symbol}")
                else:
                    report_lines.append(f"  {metal['name']}: {metal['current_price']} {metal['unit']}")
            report_lines.append("")
        
        # 总结
        report_lines.append("=" * 70)
        report_lines.append("💡 数据说明:")
        report_lines.append("1. 数据来源: 黄金价格网 (http://res.huangjinjiage.com.cn/jin.js)")
        report_lines.append("2. 伦敦金/银为国际现货价格")
        report_lines.append("3. 涨跌计算: (当前价 - 开盘价) / 开盘价 × 100%")
        report_lines.append("4. 数据仅供参考，投资需谨慎")
        report_lines.append("=" * 70)
        
        return "\n".join(report_lines)
    
    def get_simple_report(self) -> str:
        """获取简化版报告（用于邮件）"""
        data = self.get_precious_metals()
        
        if not data.get('success'):
            return f"❌ 获取贵金属数据失败: {data.get('message', '未知错误')}"
        
        report_lines = []
        report_lines.append("📊 贵金属行情速报")
        report_lines.append("=" * 50)
        
        # 重点关注伦敦金和伦敦银
        for key in ['hf_XAU', 'hf_XAG']:
            if key in data.get('data', {}):
                metal = data['data'][key]
                change_symbol = "📈" if metal.get('change', 0) >= 0 else "📉"
                change_text = ""
                
                if metal['change'] is not None:
                    change_text = f" ({change_symbol} {metal['change']:+.2f}, {metal['change_percent']:+.2f}%)"
                
                report_lines.append(f"{metal['name']}: {metal['current_price']} {metal['unit']}{change_text}")
        
        report_lines.append("=" * 50)
        report_lines.append(f"更新时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        report_lines.append("数据来源: 黄金价格网")
        
        return "\n".join(report_lines)

def main():
    """主函数"""
    parser = HuangjinjiageParser()
    
    print("🔍 正在从黄金价格网获取贵金属数据...")
    print("=" * 70)
    
    # 获取数据
    data = parser.get_precious_metals()
    
    if data['success']:
        # 生成详细报告
        report = parser.format_report(data)
        print(report)
        
        # 输出JSON格式
        import sys
        if len(sys.argv) > 1 and sys.argv[1] == '--json':
            print("\n" + "=" * 70)
            print("JSON 数据格式:")
            print(json.dumps(data, ensure_ascii=False, indent=2))
        
        return data
    else:
        print(f"❌ 获取数据失败: {data.get('message')}")
        return data

if __name__ == "__main__":
    main()