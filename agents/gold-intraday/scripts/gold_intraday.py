#!/usr/bin/env python3
"""
gold_intraday.py — 黄金积存金·短线择时（gold-short-term skill 落地）
三时段监控：下午收盘前 / 晚21点前 / 次日9点前，时段感知切换门控数据源。

产品交易时段：黄金ETF 截 15:00；积存金 可到次日 02:00。
  - afternoon(≤15:00)：ETF 518880 30min 门控（live）
  - evening(15:00~次日02:00)：ETF 已收盘 → 上金所 AU9999 实时 + XAUUSD 做价位/门控（降级）
  - premarket(02:00~09:30)：隔夜美盘已收 → XAUUSD 隔夜 + AU9999，给开盘前计划

用法：python3 gold_intraday.py [--window afternoon|evening|premarket]（缺省按当前钟点自动判定）
铁律：方向与门控分离；R:R≥1.5 才触发买点，1.2~1.5 仅关注；溢价>30元/克 拦截；缺口标注不编。
"""
import json, os, sys, urllib.request, urllib.parse, datetime, argparse

BASE = os.environ.get("FIN_DATA_BASE_URL", "http://localhost:8000")
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T = 30

def _get(path, **p):
    url = f"{BASE}{path}"
    if p: url += "?" + urllib.parse.urlencode({k:v for k,v in p.items() if v is not None})
    with urllib.request.urlopen(url, timeout=T) as r: return json.loads(r.read().decode())

def _items(d): return (d.get("items") or d.get("data") or d.get("records") or []) if isinstance(d,dict) else (d or [])

def safe(fn,label,flags):
    try: return fn()
    except Exception as e:
        flags.append(f"{label}: {type(e).__name__}:{str(e)[:60]}"); return None

def detect_window():
    h = datetime.datetime.now().hour
    if 8 <= h < 15: return "afternoon"
    if 15 <= h < 24 or h < 2: return "evening"
    return "premarket"

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--window", choices=["afternoon","evening","premarket"], default=None)
    ap.add_argument("--no-write", action="store_true")
    ap.add_argument("--alert", action="store_true", help="事件驱动:仅在可入场门控达成且信号变化时推一次,否则静默")
    a = ap.parse_args()
    win = a.window or detect_window()
    win_cn = {"afternoon":"下午收盘前(ETF末班车)","evening":"晚间夜盘(积存金可交易)","premarket":"次日盘前(开盘计划)"}[win]
    now = datetime.datetime.now()
    ymd = now.strftime("%Y%m%d"); flags=[]

    # --- AxisL: XAUUSD 日线 pivot ---
    g = safe(lambda: _get("/api/v1/findata/fx/daily", ts_code="XAUUSD.FXCM",
             start_date=(now-datetime.timedelta(days=12)).strftime("%Y%m%d"), end_date=ymd), "XAUUSD", flags)
    pivots={}; cur=None
    if g and len(_items(g))>=2:
        rows=sorted(_items(g),key=lambda x:x['trade_date']); pv=rows[-2]
        H,L,C=float(pv['bid_high']),float(pv['bid_low']),float(pv['bid_close'])
        cur=(float(rows[-1]['bid_close'])+float(rows[-1]['ask_close']))/2
        P=(H+L+C)/3
        pivots=dict(P=P,R1=2*P-L,S1=2*P-H,R2=P+(H-L),S2=P-(H-L),R3=H+2*(P-L),S3=L-2*(H-P))
    # 实时金价(伦敦金)覆盖 cur（夜盘/盘前更准）
    pm = safe(lambda: _get("/api/v1/realtime/precious-metals"), "precious-metals", flags)
    ln = None
    if pm:
        for x in _items(pm):
            if "伦敦金" in str(x.get("name","")):
                ln = x.get("current_price") or x.get("price") or x.get("last")
                break
    if ln is not None:
        try:
            cur = float(ln)
        except (TypeError, ValueError):
            flags.append(f"london: bad price {ln!r}")
            ln = None
    # --- 溢价: AU9999 vs 换算 ---
    sge = safe(lambda: _get("/api/v1/realtime/sge"), "sge", flags)
    au = None
    if sge:
        au = next((float(x['current_price']) for x in _items(sge) if x.get('ts_code')=='AU9999' and x.get('current_price')), None)
    cnh = safe(lambda: _get("/api/v1/findata/fx/daily", ts_code="USDCNH.FXCM",
               start_date=(now-datetime.timedelta(days=8)).strftime("%Y%m%d"), end_date=ymd), "USDCNH", flags)
    usdcny = 7.1
    if cnh and _items(cnh):
        r=sorted(_items(cnh),key=lambda x:x['trade_date'])[-1]; usdcny=(float(r['bid_close'])+float(r['ask_close']))/2
    prem=None; prem_flag=""
    if au and cur:
        conv=cur/31.1035*usdcny; prem=au-conv
        prem_flag = "🛑溢价超界(>30)拦截·核实盘口" if abs(prem)>30 else "✅合理(-15~+25)" if -15<=prem<=25 else "⚠️偏离"
    # 黄金T+D（夜盘人民币黄金，元/克）——用于夜盘/盘前门控
    au_td=None; td_settle=None
    if pm:
        for x in _items(pm):
            if "黄金T+D" in str(x.get("name","")):
                au_td=x.get("current_price"); td_settle=x.get("settlement") or x.get("last_close")
    # --- AxisS 门控 (时段感知) ---
    gate="数据缺口"; gate_src=""
    if win=="afternoon":
        em = safe(lambda: _get("/api/v1/findata/etf/min", ts_code="518880.SH", freq="30min"), "etf/min", flags)
        if em and len(_items(em))>=10:
            cl=[float(x['close']) for x in sorted(_items(em),key=lambda x:x['trade_time'])]
            ma5,ma10=sum(cl[-5:])/5,sum(cl[-10:])/10
            gate="✅可入场(30min偏多)" if ma5>ma10 and cl[-1]>=ma5 else "⛔不追(30min偏空)" if ma5<ma10 else "⏳观望(震荡)"
            gate_src=f"ETF518880 30min MA5{ma5:.3f}/MA10{ma10:.3f}"
        else:
            flags.append("ETF 30min 不可用，已降级门控")
            if au_td and td_settle:
                chg=(au_td/td_settle-1)*100
                gate="✅可入场(T+D兜底偏多)" if au_td>td_settle*1.001 else "⛔不追(T+D兜底偏弱)" if au_td<td_settle*0.999 else "⏳观望(T+D兜底震荡)"
                gate_src=f"黄金T+D {au_td}元/克 vs 昨结算 {td_settle}({chg:+.2f}%) [ETF 30min不可用·T+D兜底]"
            elif cur and pivots:
                gate="⏳"+("偏多区" if cur>pivots['P'] else "偏弱区")+"(双重兜底)"
                gate_src="ETF+T+D均不可用→现价vsP 兜底"
                flags.append("ETF 30min+T+D 均不可用，门控已降级")
    else:
        # 夜盘/盘前：ETF停牌 → 用黄金T+D(夜盘人民币黄金)做门控
        if au_td and td_settle:
            chg=(au_td/td_settle-1)*100
            gate="✅可入场(T+D夜盘偏多)" if au_td>td_settle*1.001 else "⛔不追(T+D夜盘偏弱)" if au_td<td_settle*0.999 else "⏳观望(T+D震荡)"
            gate_src=f"黄金T+D {au_td}元/克 vs 昨结算 {td_settle}({chg:+.2f}%)"
        elif cur and pivots:
            gate="⏳"+("偏多区" if cur>pivots['P'] else "偏弱区")+"(T+D无数据,现价vsP)"
            gate_src="T+D 数据缺口→现价vsP 兜底"; flags.append("黄金T+D 无数据，夜盘门控降级")

    # --- 价位定性 + R:R 草案(近S1低吸) ---
    axisL="数据缺口"; rr_txt=""; rr=None
    if cur and pivots:
        P,S1,R1=pivots['P'],pivots['S1'],pivots['R1']
        axisL = "近R1·偏多" if cur>=R1*0.997 else "近S1·偏空/低吸位" if cur<=S1*1.003 else ("P上方·偏强整理" if cur>P else "P下方·偏弱整理")
        # R:R 草案：低吸 S1，止损 S2，目标 P
        g2c=usdcny/31.1035  # 元/克 per $/oz
        entry,stop,target=S1,pivots['S2'],P
        if entry>stop:
            rr=(target-entry)/(entry-stop)
            rr_grade = "✅≥1.5 买点达成" if rr>=1.5 else "⚠️≥1.2 接近买点，关注" if rr>=1.2 else "❌<1.2不推荐"
            rr_txt=(f"低吸草案 入场≈S1 {entry:.0f}($)/¥{entry*g2c:.1f}克 · "
                    f"止损≈S2 {stop:.0f}/¥{stop*g2c:.1f}克 · 目标≈P {target:.0f}/¥{target*g2c:.1f}克 "
                    f"→ R:R={rr:.1f} {rr_grade}")

    # --- 事件驱动告警判定：可入场门控达成(全条件) ---
    actionable=False; signal_key=""; alert_kind=""
    if cur and pivots:
        S1=pivots['S1']; S1_cny=S1*usdcny/31.1035
        gate_ok = "可入场" in gate                       # 30min(白天)或T+D(夜盘)偏多
        rr_ok = rr is not None and rr >= 1.5              # R:R 达标
        prem_ok = (prem is not None and abs(prem)<=30)   # 溢价没超界
        # 价到 S1 低吸区：白天用伦敦金$/oz，夜盘用 T+D 元/克(现价24h不动,夜盘看T+D更准)
        if win=="afternoon":
            at_dip = cur <= S1*1.01
        else:
            at_dip = (au_td is not None and au_td <= S1_cny*1.01)
        if gate_ok and rr_ok and prem_ok and at_dip:
            actionable=True; alert_kind="低吸买点达成"
            signal_key=f"{ymd}-{win}-BUY-S1{round(S1)}"  # 当天同一时段同一买点只告警一次

    _g2c = usdcny/31.1035  # 元/克 per $/oz
    result=dict(window=win, window_cn=win_cn, as_of=now.strftime("%Y-%m-%d %H:%M"),
                xau=cur, xau_cny=round(cur*_g2c,2) if cur else None,
                usdcny=round(usdcny,4), g2c=round(_g2c,5),
                au_td=au_td, td_settle=td_settle,
                london=ln, au9999=au, premium=prem, premium_flag=prem_flag,
                pivots={k:round(v,1) for k,v in pivots.items()},
                pivots_cny={k:round(v*_g2c,2) for k,v in pivots.items()},
                axisL=axisL, gate=gate,
                gate_src=gate_src, rr=rr_txt, actionable=actionable, alert_kind=alert_kind, flags=flags)

    # --- --alert 模式：仅在"可入场达成 + 信号变化"时推一次，否则静默 ---
    if a.alert:
        os.makedirs(os.path.join(HERE,"data"),exist_ok=True)
        statef=os.path.join(HERE,"data","last_alert.json")
        last=""
        try:
            with open(statef) as f:
                last=json.load(f).get("signal_key","")
        except Exception: pass
        if actionable and signal_key!=last:
            os.makedirs(os.path.join(HERE,"reports"),exist_ok=True)
            mdf=os.path.join(HERE,"reports",f"gold-alert-{ymd}-{win}.md")
            with open(mdf,"w") as f:
                f.write("⚡ 即时告警："+alert_kind+"\n\n"+render(result))
            try:
                import subprocess
                r = subprocess.run([sys.executable, os.path.join(os.path.dirname(__file__),"dispatch.py"),
                                "--title", f"⚡黄金短线告警·{alert_kind} {now.strftime('%m-%d %H:%M')}",
                                "--md", mdf, "--channels", "email,dingtalk"], timeout=60)
                if r.returncode == 0:
                    with open(statef,"w") as f:
                        json.dump({"signal_key":signal_key,"at":result["as_of"]},f,ensure_ascii=False)
                    print(f"[ALERT SENT] {signal_key}")
                else:
                    print(f"[ALERT dispatch failed] rc={r.returncode}")
            except Exception as e:
                print(f"[ALERT dispatch failed] {e}")
        else:
            print(f"[no alert] actionable={actionable} key={signal_key or '-'} (last={last or '-'})")
        return 0

    print(json.dumps(result,ensure_ascii=False,indent=2))
    if not a.no_write:
        os.makedirs(os.path.join(HERE,"reports"),exist_ok=True)
        os.makedirs(os.path.join(HERE,"data"),exist_ok=True)
        with open(os.path.join(HERE,"data",f"gold_intraday_{ymd}_{win}.json"),"w") as f:
            json.dump(result,f,ensure_ascii=False,indent=2)
        with open(os.path.join(HERE,"reports",f"gold-intraday-{ymd}-{win}.md"),"w") as f:
            f.write(render(result))
    return 0

def render(r):
    p=r["pivots"]; L=[]
    L.append(f"# 黄金积存金·短线择时 {r['as_of']}　【{r['window_cn']}】\n")
    L.append(f"## 执行门控：{r['gate']}")
    if r['gate_src']: L.append(f"（{r['gate_src']}）")
    if r.get("au_td") and r["window"]!="afternoon":
        L.append(f"- 夜盘人民币黄金：黄金T+D **{r['au_td']} 元/克**（昨结算 {r.get('td_settle')}）— 积存金可参照")
    pc=r.get("pivots_cny",{})
    L.append(f"## 价位结构(AxisL)：{r['axisL']}")
    if p:
        L.append(f"- 现价 伦敦金 {r['xau']:.0f} $/oz ≈ **¥{r.get('xau_cny')}/克**（换算汇率 USDCNY {r.get('usdcny')}）")
        L.append("- 关键位（伦敦金 $/oz ｜ 国内换算 元/克，可直接挂单）：")
        for k,lbl in [("R2","压力R2"),("R1","压力R1"),("P","轴心P"),("S1","支撑S1"),("S2","支撑S2")]:
            if k in p: L.append(f"    · {lbl}: {p[k]:.0f} ｜ **¥{pc.get(k)}/克**")
    if r['rr']: L.append(f"## 入场草案(R:R门控)\n- {r['rr']}")
    L.append(f"## 积存金溢价\n- AU9999 现货 {r['au9999']} 元/克 ｜ 换算价 ¥{r.get('xau_cny')}/克 ｜ 溢价 {('%+.1f'%r['premium']) if r['premium'] is not None else 'NA'} 元/克 → {r['premium_flag']}")
    L.append(f"- 提示：国内换算价是伦敦金折算的“理论价”；你的浙商/工银积存金实际报价≈AU9999±点差，挂单以券商/银行 App 实时报价为准。")
    L.append("\n## 纪律提醒\n- 方向与门控分离：门控只判当下能不能下单，不替代方向；R:R≥1.5 才操作，1.2~1.5 仅关注；溢价超界先核实盘口。")
    if r["flags"]:
        L.append("\n## 数据降级标注")
        for f in r["flags"]: L.append(f"- ⚠️ {f}")
    return "\n".join(L)+"\n"

if __name__=="__main__":
    sys.exit(main())
