"""Business dates, per-share units and final subscription are never inferred."""
import pytest
from financial_products.corporate_actions import extract


def test_final_cancellation_uses_actual_settlement_day_not_announcement_or_old_count():
    text='公司总股本由1,598,053,372股变更为1,590,781,208股。公司已于2026年4月28日在中国证券登记结算有限责任公司深圳分公司办理完毕上述7,272,164股回购股份的注销事宜。董事会2026年4月30日。'
    assert extract(114,text)=={'changeDate':'2026-04-28','sharesTotal':1590781208}
    with pytest.raises(LookupError):extract(114,text.replace('已于2026年4月28日在','将在'))


def test_per_share_rights_and_actual_subscription_are_distinct_units():
    issue='本次每10股配售1股。配股价格为19.97元/股。元指人民币元。股权登记日2021年11月23日。可配售股份总数为600,801,628股。'
    assert extract(109,issue)=={'rightsRatio':.1,'rightsPrice':19.97,'currencyCode':'CNY','recordDate':'2021-11-23','rightsShares':600801628}
    result='有效认购股数（股）595,574,506 有效认购资金总额（元）11,893,622,884.82 四、本次发行的信息披露请查阅2021年11月19日在巨潮资讯网刊载的《配股说明书》。发行结果公告2021年12月2日。'
    assert extract(112,result)=={'announceDate':'2021-11-19','rightsSharesActual':595574506,'rightsProceeds':11893622884.82}
    with pytest.raises(LookupError):extract(112,result.split('四、')[0])


def test_conflicting_numeric_revisions_do_not_silently_choose_one():
    with pytest.raises(ValueError):extract(109,'人民币普通股。每10股配售1股，另一方案每10股配售2股，配股价格为19.97元/股。')
