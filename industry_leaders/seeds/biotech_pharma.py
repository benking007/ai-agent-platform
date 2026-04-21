# -*- coding: utf-8 -*-
from __future__ import annotations

"""
生物医药 / 医疗器械 / 医疗服务 / 医美 / 中药 / 血制品 / 药房 / 减肥药 龙头种子。

来源：用户提供的「生物医药行业汇总」文本（含合成生物、免疫治疗、专科、IVD、创新药、
CXO、原料药、医疗服务、消费医疗、疫苗、耗材、检测、医美、中药、血制品、药房、减肥药、
互联网医疗、医疗信息化、AI+医药、心血管/骨科/口腔/眼科/微创/内镜/脑科/血透等耗材细分）。

设计要点：
1. 一级大类 IND_BIOMED 生物医药，下挂二级主题 + 三级细分。
2. 仅入 A 股与北交所；ETF、纯港股、美股、未上市主体不入库（见 SKIP_NOTES）。
3. 耗材细分中港股标的（先健科技、康基医疗、时代天使、微创医疗等）跳过；归创通桥有 A 股 688219。
4. tier：用户/简介明示「龙头」→1；细分首位或行业代表 →1~2；枚举 →3。
"""

DESCRIPTION = "生物医药全链：创新药/CXO/IVD/器械/专科/医美/中药/血制品/药房/减肥药/耗材细分等"


# -------------------- 行业层级 --------------------

INDUSTRIES = [
    {"code": "IND_BIOMED", "name": "生物医药", "level": 1, "source": "manual",
     "description": "医药+医疗+医美+中药+血制品+药房+减肥药+信息化+AI医药"},

    # 二级
    {"code": "IND_BM_SYNBIO",   "name": "合成生物", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_IMMUNO",   "name": "免疫治疗", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_ENDO",     "name": "内窥镜", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_ORTHO",    "name": "骨科", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_EYE",      "name": "眼科", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_DENTAL",   "name": "牙科", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_IVD",      "name": "体外诊断 IVD", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_INNO",     "name": "创新药", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_GENERIC",  "name": "仿制药转创新", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_INFUSION", "name": "大输液", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_CXO",      "name": "CXO", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_API",      "name": "原料药", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_SERVICE",  "name": "医疗服务", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_CONS",     "name": "消费医疗", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_CONS_DEV", "name": "消费药械", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_DEVICE",   "name": "医疗器械综合", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_VACCINE",  "name": "疫苗", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_CONSUMP",  "name": "医疗耗材", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_TEST",     "name": "医疗检测", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_BEAUTY",   "name": "医美", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_TCM",      "name": "中药", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_BLOOD",    "name": "血制品", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_PHARMACY", "name": "药房", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_WEIGHT",   "name": "减肥药 GLP-1", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_IT",       "name": "医疗信息化", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_AI_GENE",  "name": "AI+基因", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_AI_RD",    "name": "AI+医药研发", "level": 2, "parent_code": "IND_BIOMED"},
    {"code": "IND_BM_AI_DIAG",  "name": "AI+辅助诊断", "level": 2, "parent_code": "IND_BIOMED"},

    # 耗材三级（心血管等）
    {"code": "IND_BM_CV_STENT",   "name": "心血管-冠脉支架", "level": 3, "parent_code": "IND_BM_CONSUMP"},
    {"code": "IND_BM_CVPeriph",   "name": "心血管-外周介入", "level": 3, "parent_code": "IND_BM_CONSUMP"},
    {"code": "IND_BM_CV_EPHYS",   "name": "心血管-电生理", "level": 3, "parent_code": "IND_BM_CONSUMP"},
    {"code": "IND_BM_CV_PACE",    "name": "心血管-起搏器", "level": 3, "parent_code": "IND_BM_CONSUMP"},
    {"code": "IND_BM_CV_VALVE",   "name": "心血管-心脏瓣膜", "level": 3, "parent_code": "IND_BM_CONSUMP"},
    {"code": "IND_BM_ORTHO_IMP",  "name": "骨科耗材", "level": 3, "parent_code": "IND_BM_CONSUMP"},
    {"code": "IND_BM_DENT_IMP",   "name": "口腔科耗材", "level": 3, "parent_code": "IND_BM_CONSUMP"},
    {"code": "IND_BM_EYE_IMP",    "name": "眼科耗材", "level": 3, "parent_code": "IND_BM_CONSUMP"},
    {"code": "IND_BM_MIN_SURG",   "name": "微创外科耗材", "level": 3, "parent_code": "IND_BM_CONSUMP"},
    {"code": "IND_BM_ENDO_CONS",  "name": "内镜耗材", "level": 3, "parent_code": "IND_BM_CONSUMP"},
    {"code": "IND_BM_NEURO_CONS", "name": "脑科耗材", "level": 3, "parent_code": "IND_BM_CONSUMP"},
    {"code": "IND_BM_DIALYSIS",   "name": "血液净化耗材", "level": 3, "parent_code": "IND_BM_CONSUMP"},
    {"code": "IND_BM_DEVICE_INTRO", "name": "器械公司简介池", "level": 3, "parent_code": "IND_BM_DEVICE"},
]


def _score(tier: int) -> float:
    return {1: 100.0, 2: 70.0, 3: 40.0}.get(tier, 40.0)


# (industry_code, code6, name, tier, reason)
_RAW_MAIN: list[tuple[str, str, str, int, str | None]] = [
    # 合成生物
    ("IND_BM_SYNBIO", "603739", "蔚蓝生物", 1, "合成生物代表"),
    ("IND_BM_SYNBIO", "301301", "川宁生物", 1, None),
    ("IND_BM_SYNBIO", "600873", "梅花生物", 1, None),
    ("IND_BM_SYNBIO", "688065", "凯赛生物", 1, None),
    ("IND_BM_SYNBIO", "600866", "星湖科技", 2, None),
    ("IND_BM_SYNBIO", "600789", "鲁抗医药", 2, None),
    ("IND_BM_SYNBIO", "300381", "溢多利", 2, None),
    ("IND_BM_SYNBIO", "001366", "播恩集团", 3, None),
    ("IND_BM_SYNBIO", "301258", "富士莱", 3, None),
    ("IND_BM_SYNBIO", "603079", "圣达生物", 3, None),
    ("IND_BM_SYNBIO", "000788", "北大医药", 3, None),
    ("IND_BM_SYNBIO", "832491", "欧康医药", 2, "北交所"),

    # 免疫治疗
    ("IND_BM_IMMUNO", "603222", "济民医疗", 2, None),
    ("IND_BM_IMMUNO", "000504", "南华生物", 2, None),
    ("IND_BM_IMMUNO", "000518", "四环生物", 2, None),
    ("IND_BM_IMMUNO", "300238", "冠昊生物", 1, None),
    ("IND_BM_IMMUNO", "600645", "中源协和", 1, "干细胞概念代表"),
    ("IND_BM_IMMUNO", "600227", "赤天化", 3, None),
    ("IND_BM_IMMUNO", "300314", "戴维医疗", 3, None),
    ("IND_BM_IMMUNO", "600807", "济南高新", 3, None),
    ("IND_BM_IMMUNO", "600682", "南京新百", 3, None),
    ("IND_BM_IMMUNO", "600429", "汉商集团", 3, None),
    ("IND_BM_IMMUNO", "300272", "开能健康", 3, None),
    ("IND_BM_IMMUNO", "300813", "泰林生物", 3, None),
    ("IND_BM_IMMUNO", "300147", "香雪制药", 3, None),
    ("IND_BM_IMMUNO", "688202", "美迪西", 2, None),
    ("IND_BM_IMMUNO", "301166", "优宁维", 3, None),
    ("IND_BM_IMMUNO", "300357", "我武生物", 2, None),
    ("IND_BM_IMMUNO", "300006", "莱美药业", 3, None),

    # 内窥镜
    ("IND_BM_ENDO", "300633", "开立医疗", 1, "国内彩超、内镜龙头"),
    ("IND_BM_ENDO", "688212", "澳华内镜", 1, None),
    ("IND_BM_ENDO", "688029", "南微医学", 1, "内窥镜耗材微创诊疗龙头"),
    ("IND_BM_ENDO", "688581", "安杰思", 2, None),
    ("IND_BM_ENDO", "688677", "海泰新光", 1, None),

    # 骨科（专科）
    ("IND_BM_ORTHO", "002901", "大博医疗", 1, "国内骨科植入物龙头"),
    ("IND_BM_ORTHO", "688085", "三友医疗", 2, None),
    ("IND_BM_ORTHO", "300326", "凯利泰", 1, "椎体成形微创龙头"),
    ("IND_BM_ORTHO", "688161", "威高骨科", 1, None),
    ("IND_BM_ORTHO", "688236", "春立医疗", 2, None),

    # 眼科
    ("IND_BM_EYE", "300015", "爱尔眼科", 1, None),
    ("IND_BM_EYE", "301103", "何氏眼科", 2, None),
    ("IND_BM_EYE", "301239", "普瑞眼科", 2, None),
    ("IND_BM_EYE", "002524", "光正眼科", 3, None),
    ("IND_BM_EYE", "300595", "欧普康视", 1, "角膜塑形镜细分龙头"),
    ("IND_BM_EYE", "300573", "兴齐眼药", 1, None),

    # 牙科
    ("IND_BM_DENTAL", "600763", "通策医疗", 1, None),
    ("IND_BM_DENTAL", "002622", "融钰集团", 3, None),

    # IVD
    ("IND_BM_IVD", "300832", "新产业", 1, "化学发光龙头"),
    ("IND_BM_IVD", "603658", "安图生物", 1, "化学发光龙头"),
    ("IND_BM_IVD", "688389", "普门科技", 2, None),
    ("IND_BM_IVD", "688575", "亚辉龙", 2, None),
    ("IND_BM_IVD", "300463", "迈克生物", 1, None),
    ("IND_BM_IVD", "300396", "迪瑞医疗", 1, "IVD 尿液检验龙头"),
    ("IND_BM_IVD", "688289", "圣湘生物", 2, None),
    ("IND_BM_IVD", "688253", "英诺特", 3, None),
    ("IND_BM_IVD", "603882", "金域医学", 1, "第三方医学检验龙头"),
    ("IND_BM_IVD", "300406", "九强生物", 1, "生化诊断试剂龙头"),
    ("IND_BM_IVD", "300244", "迪安诊断", 1, None),
    ("IND_BM_IVD", "688075", "安旭生物", 3, None),
    ("IND_BM_IVD", "002030", "达安基因", 1, None),
    ("IND_BM_IVD", "300676", "华大基因", 1, None),
    ("IND_BM_IVD", "002932", "明德生物", 2, None),

    # 创新药（A 股；信达/君实为港股则不入纯 A 池，君实有科创板 688180）
    ("IND_BM_INNO", "600276", "恒瑞医药", 1, "创新药龙头"),
    ("IND_BM_INNO", "300558", "贝达药业", 1, None),
    ("IND_BM_INNO", "688185", "康希诺", 1, None),
    ("IND_BM_INNO", "688235", "百济神州-U", 1, None),
    ("IND_BM_INNO", "688180", "君实生物-U", 1, None),

    # 仿制药转创新
    ("IND_BM_GENERIC", "000963", "华东医药", 1, None),
    ("IND_BM_GENERIC", "002294", "信立泰", 1, None),
    ("IND_BM_GENERIC", "600079", "人福医药", 1, None),
    ("IND_BM_GENERIC", "002262", "恩华药业", 2, None),
    ("IND_BM_GENERIC", "600196", "复星医药", 1, None),

    # 大输液
    ("IND_BM_INFUSION", "002422", "科伦药业", 1, None),
    ("IND_BM_INFUSION", "603367", "辰欣药业", 2, None),
    ("IND_BM_INFUSION", "600062", "华润双鹤", 1, "大输液代表"),

    # CXO
    ("IND_BM_CXO", "603259", "药明康德", 1, "CXO 龙头"),
    ("IND_BM_CXO", "300347", "泰格医药", 1, None),
    ("IND_BM_CXO", "002821", "凯莱英", 1, None),
    ("IND_BM_CXO", "300759", "康龙化成", 1, None),
    ("IND_BM_CXO", "300363", "博腾股份", 1, None),
    ("IND_BM_CXO", "603127", "昭衍新药", 1, None),

    # 原料药
    ("IND_BM_API", "603707", "健友股份", 2, None),
    ("IND_BM_API", "300702", "天宇股份", 2, None),
    ("IND_BM_API", "300636", "同和药业", 2, None),
    ("IND_BM_API", "002550", "千红制药", 3, None),
    ("IND_BM_API", "600521", "华海药业", 1, None),
    ("IND_BM_API", "000739", "普洛药业", 1, None),
    ("IND_BM_API", "603538", "美诺华", 2, None),
    ("IND_BM_API", "002332", "仙琚制药", 2, None),
    ("IND_BM_API", "002001", "新和成", 1, None),
    ("IND_BM_API", "600216", "浙江医药", 2, None),
    ("IND_BM_API", "002626", "金达威", 2, None),

    # 医疗服务
    ("IND_BM_SERVICE", "002044", "美年健康", 1, None),
    ("IND_BM_SERVICE", "300015", "爱尔眼科", 1, None),
    ("IND_BM_SERVICE", "600763", "通策医疗", 1, None),
    ("IND_BM_SERVICE", "000661", "长春高新", 1, None),
    ("IND_BM_SERVICE", "000516", "国际医学", 2, None),

    # 消费医疗
    ("IND_BM_CONS", "300595", "欧普康视", 1, None),
    ("IND_BM_CONS", "688050", "爱博医疗", 1, "眼科高耗综合龙头"),
    ("IND_BM_CONS", "301101", "明月镜片", 2, None),
    ("IND_BM_CONS", "300573", "兴齐眼药", 1, None),
    ("IND_BM_CONS", "300622", "博士眼镜", 2, None),

    # 消费药械
    ("IND_BM_CONS_DEV", "300122", "智飞生物", 1, None),
    ("IND_BM_CONS_DEV", "688276", "百克生物", 2, None),
    ("IND_BM_CONS_DEV", "000661", "长春高新", 1, None),
    ("IND_BM_CONS_DEV", "301263", "泰恩康", 3, None),
    ("IND_BM_CONS_DEV", "300003", "乐普医疗", 1, "心血管医疗器械龙头"),
    ("IND_BM_CONS_DEV", "300595", "欧普康视", 1, None),
    ("IND_BM_CONS_DEV", "002223", "鱼跃医疗", 1, "家用医疗器械龙头"),

    # 医疗器械综合（用户列表 + 简介龙头）
    ("IND_BM_DEVICE", "300760", "迈瑞医疗", 1, "国内医疗器械龙头"),
    ("IND_BM_DEVICE", "688271", "联影医疗", 1, "医学影像设备龙头"),
    ("IND_BM_DEVICE", "688114", "华大智造", 1, None),
    ("IND_BM_DEVICE", "300633", "开立医疗", 1, None),
    ("IND_BM_DEVICE", "600055", "万东医疗", 1, "DR 龙头"),
    ("IND_BM_DEVICE", "300003", "乐普医疗", 1, None),
    ("IND_BM_DEVICE", "688677", "海泰新光", 2, None),
    ("IND_BM_DEVICE", "300206", "理邦仪器", 1, "高端彩超+POCT"),
    ("IND_BM_DEVICE", "600587", "新华医疗", 2, None),

    # 疫苗
    ("IND_BM_VACCINE", "300122", "智飞生物", 1, None),
    ("IND_BM_VACCINE", "300601", "康泰生物", 1, None),
    ("IND_BM_VACCINE", "688276", "百克生物", 2, None),
    ("IND_BM_VACCINE", "002007", "华兰生物", 1, None),
    ("IND_BM_VACCINE", "300142", "沃森生物", 1, None),
    ("IND_BM_VACCINE", "688185", "康希诺", 2, None),

    # 医疗耗材（综合）
    ("IND_BM_CONSUMP", "300677", "英科医疗", 1, "综合型医疗护理龙头"),
    ("IND_BM_CONSUMP", "002382", "蓝帆医疗", 1, None),
    ("IND_BM_CONSUMP", "603301", "振德医疗", 1, "医用敷料龙头"),

    # 医疗检测
    ("IND_BM_TEST", "002030", "达安基因", 1, None),
    ("IND_BM_TEST", "002932", "明德生物", 2, None),
    ("IND_BM_TEST", "002432", "九安医疗", 1, None),

    # 医美（港股巨子/上美跳过；锦波北交所）
    ("IND_BM_BEAUTY", "688363", "华熙生物", 1, None),
    ("IND_BM_BEAUTY", "300957", "贝泰妮", 1, None),
    ("IND_BM_BEAUTY", "300896", "爱美客", 1, None),
    ("IND_BM_BEAUTY", "603605", "珀莱雅", 1, None),
    ("IND_BM_BEAUTY", "688366", "昊海生科", 1, None),
    ("IND_BM_BEAUTY", "002762", "金发拉比", 3, None),
    ("IND_BM_BEAUTY", "002612", "朗姿股份", 2, None),
    ("IND_BM_BEAUTY", "603983", "丸美股份", 2, None),
    ("IND_BM_BEAUTY", "300740", "水羊股份", 2, None),
    ("IND_BM_BEAUTY", "600200", "江苏吴中", 3, None),
    ("IND_BM_BEAUTY", "300856", "科思股份", 1, "防晒剂原料"),
    ("IND_BM_BEAUTY", "600223", "福瑞达", 2, None),
    ("IND_BM_BEAUTY", "832982", "锦波生物", 1, "北交所重组胶原"),

    # 中药
    ("IND_BM_TCM", "600085", "同仁堂", 1, None),
    ("IND_BM_TCM", "600566", "济川药业", 1, None),
    ("IND_BM_TCM", "000999", "华润三九", 1, None),
    ("IND_BM_TCM", "600436", "片仔癀", 1, None),
    ("IND_BM_TCM", "600750", "江中药业", 2, None),
    ("IND_BM_TCM", "600285", "羚锐制药", 2, None),

    # 血制品
    ("IND_BM_BLOOD", "000403", "派林生物", 1, None),
    ("IND_BM_BLOOD", "600161", "天坛生物", 1, None),
    ("IND_BM_BLOOD", "002252", "上海莱士", 1, None),
    ("IND_BM_BLOOD", "002007", "华兰生物", 1, None),
    ("IND_BM_BLOOD", "300294", "博雅生物", 2, None),
    ("IND_BM_BLOOD", "002880", "卫光生物", 3, None),
    ("IND_BM_BLOOD", "300318", "博晖创新", 3, None),

    # 药房（漱玉平民 301017）
    ("IND_BM_PHARMACY", "603939", "益丰药房", 1, None),
    ("IND_BM_PHARMACY", "603233", "大参林", 1, None),
    ("IND_BM_PHARMACY", "002727", "一心堂", 1, None),
    ("IND_BM_PHARMACY", "605266", "健之佳", 2, None),
    ("IND_BM_PHARMACY", "301017", "漱玉平民", 2, None),
    ("IND_BM_PHARMACY", "600998", "九州通", 1, None),
    ("IND_BM_PHARMACY", "000028", "国药一致", 1, None),

    # 减肥药
    ("IND_BM_WEIGHT", "300255", "常山药业", 1, "GLP-1 概念代表"),
    ("IND_BM_WEIGHT", "300199", "翰宇药业", 1, None),
    ("IND_BM_WEIGHT", "688166", "博瑞医药", 2, None),
    ("IND_BM_WEIGHT", "000766", "通化金马", 3, None),
    ("IND_BM_WEIGHT", "301509", "金凯生科", 2, None),
    ("IND_BM_WEIGHT", "688076", "诺泰生物", 2, None),
    ("IND_BM_WEIGHT", "688117", "圣诺生物", 2, None),
    ("IND_BM_WEIGHT", "301393", "昊帆生物", 2, None),
    ("IND_BM_WEIGHT", "300630", "普利制药", 3, None),
    ("IND_BM_WEIGHT", "000963", "华东医药", 1, None),
    ("IND_BM_WEIGHT", "002317", "众生药业", 2, None),

    # 医疗信息化
    ("IND_BM_IT", "002777", "久远银海", 1, None),
    ("IND_BM_IT", "000503", "国新健康", 2, None),
    ("IND_BM_IT", "300253", "卫宁健康", 1, None),
    ("IND_BM_IT", "300451", "创业慧康", 1, None),
    ("IND_BM_IT", "300168", "万达信息", 2, None),

    # AI+基因
    ("IND_BM_AI_GENE", "300676", "华大基因", 1, None),
    ("IND_BM_AI_GENE", "688114", "华大智造", 1, None),
    ("IND_BM_AI_GENE", "688315", "诺禾致源", 2, None),
    ("IND_BM_AI_GENE", "000710", "贝瑞基因", 2, None),

    # AI+医药研发
    ("IND_BM_AI_RD", "301230", "泓博医药", 1, None),
    ("IND_BM_AI_RD", "603259", "药明康德", 1, None),
    ("IND_BM_AI_RD", "688222", "成都先导", 2, None),

    # AI+辅助诊断
    ("IND_BM_AI_DIAG", "688271", "联影医疗", 1, "影像 AI"),
    ("IND_BM_AI_DIAG", "600055", "万东医疗", 2, "影像"),
    ("IND_BM_AI_DIAG", "603882", "金域医学", 1, "病理"),
    ("IND_BM_AI_DIAG", "688393", "安必平", 2, "病理"),
    ("IND_BM_AI_DIAG", "300341", "麦克奥迪", 2, "病理"),
    ("IND_BM_AI_DIAG", "603108", "润达医疗", 2, None),
    ("IND_BM_AI_DIAG", "300288", "朗玛信息", 3, None),

    # 心血管耗材
    ("IND_BM_CV_STENT", "300003", "乐普医疗", 1, "冠脉支架"),
    ("IND_BM_CV_STENT", "688108", "赛诺医疗", 2, None),
    ("IND_BM_CV_STENT", "002382", "蓝帆医疗", 1, None),

    ("IND_BM_CVPeriph", "688016", "心脉医疗", 1, "外周/主动脉介入龙头"),
    ("IND_BM_CVPeriph", "688617", "惠泰医疗", 1, "外周+电生理龙头"),
    ("IND_BM_CVPeriph", "688219", "归创通桥", 2, "外周介入 A 股"),

    ("IND_BM_CV_EPHYS", "688617", "惠泰医疗", 1, None),
    ("IND_BM_CV_EPHYS", "688351", "微电生理-U", 2, None),

    ("IND_BM_CV_PACE", "300003", "乐普医疗", 1, None),

    # 心脏瓣膜：A 股佰仁医疗；港股启明/心通见 seeds/hk_biomed.py（listing=HK）
    ("IND_BM_CV_VALVE", "688198", "佰仁医疗", 1, "心脏瓣膜；港股启明/心通见 hk_biomed"),
]

_RAW = list(_RAW_MAIN)

# 骨科耗材
_RAW.extend([
    ("IND_BM_ORTHO_IMP", "688161", "威高骨科", 1, "脊柱/关节/创伤"),
    ("IND_BM_ORTHO_IMP", "002901", "大博医疗", 1, None),
    ("IND_BM_ORTHO_IMP", "688085", "三友医疗", 2, None),
    ("IND_BM_ORTHO_IMP", "300326", "凯利泰", 2, None),
    ("IND_BM_ORTHO_IMP", "688314", "奥精医疗", 2, "骨修复材料"),
    ("IND_BM_ORTHO_IMP", "300869", "康泰医学", 3, "用户原文骨科骨填充列康泰医学；主营监护，标 tier3"),
])

# 口腔科耗材
_RAW.extend([
    ("IND_BM_DENT_IMP", "002901", "大博医疗", 2, "种植体相关"),
    ("IND_BM_DENT_IMP", "688161", "威高骨科", 2, None),
    ("IND_BM_DENT_IMP", "688085", "三友医疗", 2, None),
    ("IND_BM_DENT_IMP", "300653", "正海生物", 1, "骨粉&口腔修复膜龙头"),
])

# 眼科耗材
_RAW.extend([
    ("IND_BM_EYE_IMP", "688366", "昊海生科", 1, "人工晶体"),
    ("IND_BM_EYE_IMP", "688050", "爱博医疗", 1, "OK镜+人工晶体"),
    ("IND_BM_EYE_IMP", "300595", "欧普康视", 1, "OK镜"),
    ("IND_BM_EYE_IMP", "301101", "明月镜片", 2, "离焦镜"),
])

# 微创外科
_RAW.extend([
    ("IND_BM_MIN_SURG", "300003", "乐普医疗", 1, "吻合器"),
    ("IND_BM_MIN_SURG", "688013", "天臣医疗", 2, "吻合器"),
])

# 内镜耗材
_RAW.extend([
    ("IND_BM_ENDO_CONS", "688029", "南微医学", 1, "内镜耗材龙头"),
])

# 脑科耗材
_RAW.extend([
    ("IND_BM_NEURO_CONS", "688198", "佰仁医疗", 2, "硬脑膜"),
    ("IND_BM_NEURO_CONS", "300238", "冠昊生物", 2, "硬脑膜"),
    ("IND_BM_NEURO_CONS", "300653", "正海生物", 2, "硬脑膜"),
    ("IND_BM_NEURO_CONS", "688219", "归创通桥", 2, "弹簧圈/取栓等；心玮/沛嘉为港股未入"),
])

# 血液净化
_RAW.extend([
    ("IND_BM_DIALYSIS", "300453", "三鑫医疗", 1, "透析类"),
    ("IND_BM_DIALYSIS", "300529", "健帆生物", 1, "血液灌流龙头"),
])

# 器械公司简介池（用户文末简介，与前面重复的股票仍单独挂一行业便于「简介检索」）
_DEVICE_INTRO = [
    ("300760", "迈瑞医疗", 1, "国内医疗器械龙头"),
    ("688271", "联影医疗", 1, "医学影像设备龙头"),
    ("002223", "鱼跃医疗", 1, "家用医疗器械龙头"),
    ("300003", "乐普医疗", 1, "心血管医疗器械领域龙头"),
    ("300358", "楚天科技", 1, "医药装备龙头"),
    ("002901", "大博医疗", 1, "国内骨科植入物龙头"),
    ("300326", "凯利泰", 1, "椎体成形微创，骨科手术器械龙头"),
    ("688085", "三友医疗", 2, "脊柱类植入耗材、创伤类耗材"),
    ("300396", "迪瑞医疗", 1, "IVD 尿液检验领域龙头"),
    ("300633", "开立医疗", 1, "国内彩超、内镜龙头"),
    ("300206", "理邦仪器", 1, "高端彩超+POCT领域龙头"),
    ("300453", "三鑫医疗", 1, "一次性无菌注输类医疗器械龙头"),
    ("603301", "振德医疗", 1, "医用敷料行业龙头"),
    ("300030", "阳普医疗", 2, "真空采血系统"),
    ("300677", "英科医疗", 1, "综合型医疗护理龙头"),
    ("600529", "山东药玻", 1, "药用玻璃管制瓶龙头"),
    ("300529", "健帆生物", 1, "国内血液灌流龙头"),
    ("300595", "欧普康视", 1, "角膜塑形镜细分领域龙头"),
    ("688029", "南微医学", 1, "内窥镜耗材国内微创诊疗龙头"),
    ("002950", "奥美医疗", 1, "国内医用耗材龙头"),
    ("300653", "正海生物", 1, "国内生物再生材料龙头"),
    ("300406", "九强生物", 1, "国内生化诊断试剂龙头"),
    ("300463", "迈克生物", 2, "化学发光/分子诊断"),
    ("300685", "艾德生物", 1, "肿瘤基因检测细分龙头"),
    ("300642", "透景生命", 2, "肿瘤诊断"),
    ("300246", "宝莱特", 2, "肾透析"),
    ("603309", "康德莱", 2, "穿刺输注器械"),
    ("300298", "三诺生物", 1, "国内血糖监测系统龙头"),
    ("600055", "万东医疗", 1, "国内DR龙头企业"),
    ("300562", "乐心医疗", 3, "家用医疗健康设备"),
    ("603658", "安图生物", 1, "国内化学发光龙头"),
    ("688016", "心脉医疗", 1, "国产主动脉介入龙头"),
    ("688050", "爱博医疗", 1, "眼科高耗综合龙头"),
]
for code, name, tier, reason in _DEVICE_INTRO:
    _RAW.append(("IND_BM_DEVICE_INTRO", code, name, tier, reason))

LEADERS = [
    {
        "industry_code": ind,
        "stock_code": code,
        "stock_name": name,
        "tier": tier,
        "tag": {1: "absolute", 2: "sub", 3: "candidate"}[tier],
        "source": "manual",
        "reason": reason,
        "score": _score(tier),
        "start_date": "2026-04-21",
        "extra": None,
    }
    for (ind, code, name, tier, reason) in _RAW
]

SKIP_NOTES = {
    "etf_fund": ["XBI", "恒生医疗ETF", "创新药ETF", "医疗ETF", "医疗服务ETF", "医疗器械ETF", "中药ETF"],
    "hk_moved_to_pack": "上述港股标的已改入 seeds/hk_biomed.py（listing=HK），请执行 seed-pack hk_biomed",
    "hk_only_legacy_note": [
        "原 A 股包跳过项已迁移：信达生物/海吉亚/锦欣生殖/京东健康/阿里健康/平安好医生/微创/先健/先瑞达/康基/时代天使/沛嘉/心玮/巨子/上美/威高股份",
    ],
    "us_or_delisted": ["逸仙电商", "泰邦生物美股退市"],
    "not_listed": ["远大蜀阳"],
    "note_ortho_fill": "用户原文骨科骨填充列「康泰医学」与常见骨科材料标的差异大，已标 tier3 并保留 reason",
}
