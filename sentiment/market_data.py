"""
市场数据采集模块
从 AKShare 和私有金融 API 获取市场行情、资金流向、情绪强度等数据
"""

import logging
from datetime import datetime, timedelta
from typing import Optional

import requests

import config

logger = logging.getLogger(__name__)


class MarketDataCollector:
    """市场数据采集器，整合 AKShare 和私有 API"""

    def __init__(self):
        self.fin_api_base = config.FIN_API_BASE
        self._akshare_available = None

    # ================================================================
    #  私有 API 数据源
    # ================================================================

    def _fin_api_get(self, path: str, params: dict = None) -> Optional[dict]:
        """调用私有金融 API"""
        url = f"{self.fin_api_base}{path}"
        try:
            resp = requests.get(url, params=params, timeout=config.FIN_API_TIMEOUT)
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            logger.warning(f"私有API请求失败 {path}: {e}")
            return None

    def get_realtime_quotes(self) -> Optional[list]:
        """获取实时指数行情（私有API）"""
        data = self._fin_api_get("/api/v1/realtime/quotes")
        if data and "items" in data:
            logger.info(f"获取实时行情: {data['count']} 个指数")
            return data["items"]
        return None

    def get_ths_flash_news(self, limit: int = 30) -> list:
        """获取同花顺快讯（私有API）"""
        data = self._fin_api_get("/api/v1/sources/ths_flash/latest", {"limit": limit})
        if data and "items" in data:
            logger.info(f"获取同花顺快讯: {data['count']} 条")
            return data["items"]
        return []

    def get_emo_strength(self, date: str = None) -> Optional[dict]:
        """获取情绪强度策略数据（私有API）"""
        if date is None:
            date = datetime.now().strftime("%Y-%m-%d")
        data = self._fin_api_get("/api/v1/strategies/emo_strength", {"date": date})
        if data and "items" in data:
            logger.info(f"获取情绪强度: {data['count']} 条异动")
            return data
        return None

    def get_org_consensus(self, date: str = None) -> Optional[dict]:
        """获取机构共识/龙虎榜（私有API）"""
        if date is None:
            date = datetime.now().strftime("%Y-%m-%d")
        data = self._fin_api_get("/api/v1/strategies/org_consensus", {"date": date})
        if data and "items" in data:
            logger.info(f"获取机构共识: {data['count']} 条")
            return data
        return None

    # ================================================================
    #  AKShare 数据源
    # ================================================================

    def _check_akshare(self) -> bool:
        """检查 AKShare 是否可用"""
        if self._akshare_available is not None:
            return self._akshare_available
        try:
            import akshare  # noqa: F401
            self._akshare_available = True
        except ImportError:
            logger.warning("AKShare 未安装，部分数据不可用")
            self._akshare_available = False
        return self._akshare_available

    def get_north_fund(self) -> Optional[dict]:
        """获取北向资金和涨跌家数（AKShare）"""
        if not self._check_akshare():
            return None
        try:
            import akshare as ak
            hsgt = ak.stock_hsgt_fund_flow_summary_em()
            north = hsgt[hsgt["资金方向"] == "北向"]

            total_inflow = 0
            total_up = 0
            total_down = 0
            total_flat = 0

            for _, row in north.iterrows():
                total_inflow += float(row.get("资金净流入", 0) or 0)
                total_up += int(row.get("上涨数", 0) or 0)
                total_down += int(row.get("下跌数", 0) or 0)
                total_flat += int(row.get("持平数", 0) or 0)

            result = {
                "net_inflow": total_inflow,  # 单位：元
                "net_inflow_billion": round(total_inflow / 1e8, 2),  # 亿
                "up_count": total_up,
                "down_count": total_down,
                "flat_count": total_flat,
            }
            logger.info(
                f"北向资金: 净流入{result['net_inflow_billion']}亿, "
                f"上涨{total_up}/下跌{total_down}"
            )
            return result
        except Exception as e:
            logger.warning(f"获取北向资金失败: {e}")
            return None

    def get_limit_stats(self, date: str = None) -> Optional[dict]:
        """获取涨跌停统计（AKShare）"""
        if not self._check_akshare():
            return None
        if date is None:
            date = datetime.now().strftime("%Y%m%d")
        else:
            date = date.replace("-", "")
        try:
            import akshare as ak
            limit_up_df = ak.stock_zt_pool_em(date=date)
            limit_up_count = len(limit_up_df)

            try:
                limit_down_df = ak.stock_zt_pool_dtgc_em(date=date)
                limit_down_count = len(limit_down_df)
            except Exception:
                limit_down_count = 0

            # 最高连板数
            max_streak = 0
            if "连板数" in limit_up_df.columns and len(limit_up_df) > 0:
                max_streak = int(limit_up_df["连板数"].max())

            result = {
                "limit_up": limit_up_count,
                "limit_down": limit_down_count,
                "max_streak": max_streak,
            }
            logger.info(
                f"涨跌停: 涨停{limit_up_count}, 跌停{limit_down_count}, "
                f"最高连板{max_streak}"
            )
            return result
        except Exception as e:
            logger.warning(f"获取涨跌停统计失败: {e}")
            return None

    def get_index_kline(
        self, symbol: str = "sh000300", days: int = 30
    ) -> Optional[list]:
        """获取指数 K 线数据用于技术分析（AKShare）"""
        if not self._check_akshare():
            return None
        try:
            import akshare as ak
            end = datetime.now().strftime("%Y%m%d")
            start = (datetime.now() - timedelta(days=days + 15)).strftime("%Y%m%d")

            kline = ak.stock_zh_index_daily_em(
                symbol=symbol, start_date=start, end_date=end
            )
            records = kline.to_dict("records")
            logger.info(f"获取指数K线 {symbol}: {len(records)} 条")
            return records
        except Exception as e:
            logger.warning(f"获取指数K线失败: {e}")
            return None

    def get_index_quotes_akshare(self) -> Optional[list]:
        """获取指数行情和成交额（AKShare 备用）"""
        if not self._check_akshare():
            return None
        try:
            import akshare as ak
            idx = ak.stock_zh_index_spot_em(symbol="沪深重要指数")
            records = idx.to_dict("records")
            logger.info(f"获取指数行情(AKShare): {len(records)} 个")
            return records
        except Exception as e:
            logger.warning(f"获取指数行情失败: {e}")
            return None

    # ================================================================
    #  汇总采集
    # ================================================================

    def collect_all(self) -> dict:
        """
        采集所有市场数据

        Returns:
            包含各维度数据的字典
        """
        logger.info("开始采集市场数据...")
        result = {
            # 私有API
            "realtime_quotes": None,
            "ths_flash": [],
            "emo_strength": None,
            "org_consensus": None,
            # AKShare
            "north_fund": None,
            "limit_stats": None,
            "index_kline": None,
            # 元信息
            "collected_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "sources_status": {},
        }

        # 1. 私有API数据
        result["realtime_quotes"] = self.get_realtime_quotes()
        result["sources_status"]["realtime_quotes"] = result["realtime_quotes"] is not None

        result["ths_flash"] = self.get_ths_flash_news(limit=30)
        result["sources_status"]["ths_flash"] = len(result["ths_flash"]) > 0

        result["emo_strength"] = self.get_emo_strength()
        result["sources_status"]["emo_strength"] = result["emo_strength"] is not None

        result["org_consensus"] = self.get_org_consensus()
        result["sources_status"]["org_consensus"] = result["org_consensus"] is not None

        # 2. AKShare数据
        result["north_fund"] = self.get_north_fund()
        result["sources_status"]["north_fund"] = result["north_fund"] is not None

        result["limit_stats"] = self.get_limit_stats()
        result["sources_status"]["limit_stats"] = result["limit_stats"] is not None

        result["index_kline"] = self.get_index_kline()
        result["sources_status"]["index_kline"] = result["index_kline"] is not None

        available = sum(1 for v in result["sources_status"].values() if v)
        total = len(result["sources_status"])
        logger.info(f"市场数据采集完成: {available}/{total} 个数据源可用")

        return result
