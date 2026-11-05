"""Fixed official EIA historical tables: observations, never guessed release dates."""
from __future__ import annotations

from datetime import date,timedelta
from html import unescape
import re

from .supplementary_mappings import number,record

MONTHS={month:index for index,month in enumerate(('Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'),1)}
SERIES={
 218:{'990900003':('WPULEUS3','美国炼厂可运行产能利用率','Percent','Weekly U.S. Percent Utilization of Refinery Operable Capacity','W')},
 219:{'990900001':('WCESTUS1','美国商业原油库存（不含战略储备）','Thousand Barrels','Weekly U.S. Ending Stocks excluding SPR of Crude Oil','W'),
      '990900002':('WGTSTUS1','美国总汽油库存','Thousand Barrels','Weekly U.S. Ending Stocks of Total Gasoline','W')},
 220:{'888000001':('RWTC','库欣WTI原油现货FOB','Dollars per Barrel','Cushing, OK WTI Spot Price FOB','D')},
}


def endpoint(series):
    symbol,_,_,_,frequency=series
    if symbol=='RWTC':
        return 'https://www.eia.gov/dnav/pet/hist/RWTCD.htm'
    return 'https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s='+symbol+'&f='+frequency


def _text(value):
    return ' '.join(unescape(re.sub('<[^>]+>',' ',value)).split())


def parse(document,code,definition,start,end):
    """Verify exact title/units and retain dated official table observations."""
    _,label,unit,heading,frequency=definition
    title=re.search(r'<title>(.*?)</title>',document,re.S|re.I)
    title=_text(title[1]) if title else ''
    if heading not in title or unit not in title or len(document.encode())>4000000:
        raise ValueError('Wrong EIA series/title/unit')
    output={}
    for row in re.findall(r'<tr\b[^>]*>(.*?)</tr>',document,re.S|re.I):
        cells=[(kind.upper(),_text(value)) for kind,value in re.findall(
            r'<td\b[^>]*\bclass=[\'"](B[356])[\'"][^>]*>(.*?)</td>',row,re.S|re.I)]
        if not cells or cells[0][0]!='B6':
            continue
        stamp=cells[0][1]
        if frequency=='W':
            match=re.fullmatch(r'(\d{4})-([A-Z][a-z]{2})',stamp)
            if not match:
                continue
            year,month=int(match[1]),MONTHS[match[2]]
            observations=[]
            body=cells[1:]
            if len(body)%2:
                raise ValueError('Weekly EIA table alignment changed')
            for offset in range(0,len(body),2):
                left,right=body[offset:offset+2]
                if left[0]!='B5' or right[0]!='B3':
                    raise ValueError('Weekly EIA column meaning changed')
                if not left[1] and not right[1]:
                    continue
                parts=re.fullmatch(r'(\d{2})/(\d{2})',left[1])
                if not parts or int(parts[1])!=month:
                    raise ValueError('EIA week-ending date does not match source month')
                observations.append((date(year,month,int(parts[2])),right[1]))
        else:
            match=re.fullmatch(r'(\d{4}) ([A-Z][a-z]{2})-\s*(\d{1,2}) to ([A-Z][a-z]{2})-\s*(\d{1,2})',stamp)
            if not match:
                continue
            year,first_month,first_day=int(match[1]),MONTHS[match[2]],int(match[3])
            last_month,last_day=MONTHS[match[4]],int(match[5])
            first=date(year,first_month,first_day)
            last=date(year+(last_month<first_month),last_month,last_day)
            values=[value for kind,value in cells[1:] if kind=='B3']
            if first.weekday()!=0 or (last-first).days!=4 or len(values)!=5:
                raise ValueError('EIA daily weekday grid changed')
            observations=[(first+timedelta(days=index),value) for index,value in enumerate(values)]
        for when,value in observations:
            if not start<=when.isoformat()<=end or value in ('','NA','N/A','--','-'):
                continue
            numeric=float(number(value.replace(',','')))
            if when in output and output[when]!=numeric:
                raise ValueError('Conflicting official EIA observations')
            output[when]=numeric
    if not output:
        raise ValueError('No actual EIA observations in requested window')
    return [record(code+':'+when.isoformat(),dict(indicatorCode=int(code),indicatorName=label,endDate=when.isoformat(),dataValue=value))
            for when,value in sorted(output.items())]
