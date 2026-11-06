"""Literal issuer rights/cancellation figures; no daily-share delta inference."""
from datetime import date
import re

NUM=r'[0-9][0-9,]*(?:\.[0-9]+)?'
DAY=r'(20\d{2})年(\d{1,2})月(\d{1,2})日'


def unique(values,label):
    found=set(values)
    if len(found)>1:raise ValueError('Conflicting literal '+label)
    return next(iter(found),None)


def numeric(values,label):
    return unique([float(v.replace(',','')) for v in values],label)


def iso(parts):return date(*map(int,parts)).isoformat()


def extract(number,text):
    compact=re.sub(r'\s+','',text)
    if number==109:
        pairs=re.findall(r'每('+NUM+r')股配(?:售)?('+NUM+r')股',compact)
        ratio=unique([float(b.replace(',',''))/float(a.replace(',','')) for a,b in pairs if float(a.replace(',',''))>0],'rights ratio')
        price=numeric(re.findall(r'(?:配股价格(?:为|：)?|配股价(?:为|：)?)('+NUM+r')元[/／]股',compact),'rights price')
        if ratio is None or price is None:raise LookupError('No exact per-share rights ratio/price')
        if not re.search(r'人民币普通股|元指人民币元|每股人民币',compact):raise LookupError('Unproven rights currency')
        row={'rightsRatio':ratio,'rightsPrice':price,'currencyCode':'CNY'}
        records=[iso(x) for x in re.findall(r'(?:发行)?股权登记日'+DAY,compact)]
        if records:row['recordDate']=unique(records,'record date')
        shares=numeric(re.findall(r'(?:可配售股份总数(?:为)?|可配售股份数量(?:为)?)[：:]?('+NUM+r')股',compact),'rights quantity')
        if shares is not None:row['rightsShares']=shares
        return row
    if number==112:
        shares=numeric(re.findall(r'有效认购股数[（(]股[）)]('+NUM+r')',compact),'actual subscribed shares')
        proceeds=numeric(re.findall(r'有效认购资金总额[（(]元[）)]('+NUM+r')',compact),'actual proceeds')
        if shares is None or proceeds is None:raise LookupError('Actual final subscription figures absent')
        # The original field is prospectus publication, NOT result publication.
        # Only a literal date in the result's information-disclosure section
        # attached to the original prospectus reference attests it.
        section=compact.split('本次发行的信息披露',1)
        dates=[]
        if len(section)==2:
            for match in re.finditer(DAY,section[1][:1000]):
                if re.search(r'配股说(?:\d{1,3})?明书',section[1][match.end():match.end()+220]):dates.append(iso(match.groups()))
        announced=unique(dates,'prospectus publication date')
        if announced is None:raise LookupError('Original prospectus publication date absent')
        return {'announceDate':announced,'rightsSharesActual':shares,'rightsProceeds':proceeds}
    if number==114:
        values=re.findall(r'(?:公司)?总股本由'+NUM+r'股(?:变更为|减少至|增加至)('+NUM+r')股',compact)
        shares=numeric(values,'post-change total shares')
        if shares is None:raise LookupError('No explicit final total-share figure')
        dates=[]
        for match in re.finditer(r'(?:公司)?已于'+DAY+r'[^。；]{0,120}(?:办理完毕|办理完成)[^。；]{0,90}(?:注销|变更)[^。；]{0,20}(?:手续|事宜)',compact):dates.append(iso(match.groups()))
        actual=unique(dates,'actual completed share change date')
        if actual is None:raise LookupError('No actual completed share-change date; publication is not substituted')
        if shares<=0 or shares!=int(shares):raise ValueError('Invalid actual total shares')
        return {'changeDate':actual,'sharesTotal':shares}
    raise ValueError('Unknown fixed corporate action')
