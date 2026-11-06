"""Official economic documents to dated facts, with explicit units and no inferred release dates."""
from __future__ import annotations
from calendar import monthrange
from datetime import date
import csv,io,re
from decimal import Decimal
from lxml import html
from pypdf import PdfReader
from .supplementary_mappings import number,record
from .remaining_macro_profiles import ENTRIES


def clean(value):return re.sub(r'\s+','',str(value)).replace('\u3000','')
def end_month(year,month):return date(int(year),int(month),monthrange(int(year),int(month))[1]).isoformat()
def labels(n):
    props=ENTRIES[n]['requestSchema']['properties']
    spec=next(value for key,value in props.items() if key in {'indCodes','indicatorCodes','indexCodes'})
    return dict(re.findall(r'(\d{9})代表([^,，;；\n]+)',spec.get('description','')))

def document(raw):
    if isinstance(raw,bytes):
        try:raw=raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            if not re.search(br'charset\s*=[\"\']?(?:gbk|gb2312|gb18030)',raw[:4096],re.I):raise ValueError('Unverified official HTML encoding')
            raw=raw.decode('gb18030',errors='strict')
    tree=html.fromstring(raw)
    text=' '.join(' '.join(tree.itertext()).split())
    title=' '.join(tree.xpath('//title/text()'))
    rows=[[' '.join(' '.join(cell.itertext()).split()) for cell in row.xpath('./td|./th')] for row in tree.xpath('//tr')]
    publication=None
    for meta in tree.xpath('//meta'):
        if (meta.get('name') or '').lower() in {'pubdate','publishdate','publicationdate','date'}:
            match=re.search(r'(\d{4})[-/](\d{2})[-/](\d{2})',meta.get('content',''))
            if match:publication=date(*map(int,match.groups())).isoformat();break
    if publication is None:
        match=re.search(r'(20\d{2})[-/](\d{2})[-/](\d{2})(?:\s|$)',text)
        if match:publication=date(*map(int,match.groups())).isoformat()
    return tree,text,title,rows,publication


def fact(n,code,value,end,published=None,label=None):
    props=ENTRIES[n]['responseSchema']['properties']['data']['items']['properties']
    code_key='indCode' if 'indCode' in props else 'indicatorCode' if 'indicatorCode' in props else 'indexCode'
    name_key='indName' if 'indName' in props else 'indicatorName' if 'indicatorName' in props else 'indexName'
    date_key='endDt' if 'endDt' in props else 'endDate'
    val_key='dataVal' if 'dataVal' in props else 'dataValue'
    pub_key=next((key for key in ('pubDt','publishDate','pubDate') if key in props),None)
    row={code_key:int(code),name_key:label or labels(n).get(str(code),str(code)),date_key:end,val_key:float(number(value))}
    if published and pub_key:row[pub_key]=published
    return record(str(code)+':'+end,row)


def _period(title):
    match=re.search(r'(20\d{2})年\s*1\s*[—–－-]\s*(\d{1,2})\s*月',title)
    if match:return end_month(*match.groups())
    match=re.search(r'(20\d{2})年(前三季度|上半年|一季度|第一季度|全年)',title)
    if match:return end_month(match[1],{'前三季度':9,'上半年':6,'一季度':3,'第一季度':3,'全年':12}[match[2]])
    match=re.search(r'(20\d{2})年(?:全国|全年|固定|中国)',title)
    if match:return end_month(match[1],12)
    raise ValueError('Official statistical period is absent')


def nbs(n,raw):
    _,text,title,rows,published=document(raw);end=_period(title)
    if not published:raise ValueError('Official release date absent')
    output=[]
    if n==192:
        if '社会消费品零售总额' not in title or '亿元' not in text:raise ValueError('Wrong retail document/unit')
        mapping={'城镇':['110232455','110232460','110232456','110232459'],
                 '乡村':['110232462','110232468','110232461','110232466']}
        for row in rows:
            key=clean(row[0]) if row else ''
            if key in mapping and len(row)==5:
                for code,value in zip(mapping[key],row[1:]):
                    if clean(value) not in {'-','—',''}:output.append(fact(n,code,clean(value),end,published))
    elif n==194:
        if '固定资产投资' not in title or '%' not in text:raise ValueError('Wrong investment document')
        mapping={'其中：国有控股':'110115280','国有及国有控股':'110115280','新建':'110114485','扩建':'110114484','改建':'110114483',
                 '建筑安装工程':'110114481','设备工器具购置':'110114479','其他费用':'110114672'}
        for row in rows:
            if len(row)==2 and clean(row[0]) in mapping and clean(row[1]) not in {'-',''}:
                output.append(fact(n,mapping[clean(row[0])],clean(row[1]),end,published))
    elif n==198:
        if '房地产' not in title:raise ValueError('Wrong real estate document')
        mapping=[('110116170','110116171'),('110116448','110116449'),('110116444','110116445'),('110116442','110116443')]
        start=next((i for i,row in enumerate(rows) if row and clean(row[0])=='房地产开发投资（亿元）'),None)
        if start is None:raise ValueError('Real estate investment section absent')
        block=rows[start:start+4]
        if [clean(row[0]) for row in block]!=['房地产开发投资（亿元）','其中：住宅','办公楼','商业营业用房']:raise ValueError('Real estate section roles changed')
        for row,codes in zip(block,mapping):
            if len(row)!=3:raise ValueError('Real estate source columns changed')
            output.extend(fact(n,code,clean(value),end,published) for code,value in zip(codes,row[1:]))
    else:raise ValueError('Unsupported NBS parser')
    unique={row['key']:row for row in output}
    if not unique:raise ValueError('Official indicators absent')
    return list(unique.values())


def fiscal(raw):
    _,text,title,_,published=document(raw);flat=clean(text);end=_period(title)
    match=re.search(r'全国一般公共预算支出([\d.]+)亿元，同比(增长|下降)([\d.]+)%',flat)
    if not match or not published:raise ValueError('Fiscal meaning/unit/date absent')
    amount,direction,growth=match.groups()
    return [fact(197,'110002480',amount,end,published),fact(197,'110002481',str(number(growth)*(-1 if direction=='下降' else 1)),end,published)]


def eia_monthly(raw):
    _,_,title,rows,_=document(raw)
    if 'U.S. Field Production of Crude Oil' not in title or 'Thousand Barrels per Day' not in title:raise ValueError('Wrong EIA monthly series/unit')
    output=[]
    for row in rows:
        if len(row)!=13 or not re.fullmatch(r'\d{4}',clean(row[0])):continue
        for month,value in enumerate(row[1:],1):
            if re.fullmatch(r'-?\d[\d,]*(?:\.\d+)?',clean(value)):
                output.append(fact(215,'150011055',clean(value).replace(',',''),end_month(row[0],month),label='美国原油月度日均产量（千桶/日）'))
    if not output:raise ValueError('No EIA monthly observations')
    return output


SAFE_ROWS={'110349001':23,'110349002':24,'110349003':25,'110349004':27,'110349005':28,'110349008':29,
           '110349011':30,'110349012':31,'110349015':32,'110349018':33,'110349019':34,'110349020':35,
           '110349021':36,'110349022':37,'110349026':38,'110349030':39}
SAFE_NAMES=['金融账户差额','金融账户资产','金融账户负债','直接投资差额','直接投资资产','直接投资负债',
            '证券投资差额','证券投资资产','证券投资负债','金融衍生工具差额','金融衍生工具资产','金融衍生工具负债',
            '其他投资差额','其他投资资产','其他投资负债','储备资产差额']

def safe_bpm6(raw):
    _,text,title,rows,published=document(raw)
    quarter=re.search(r'(20\d{2})年([一二三四])季度',title)
    if not quarter or not published or '亿美元' not in clean(text):raise ValueError('SAFE quarter/USD/release absent')
    end=end_month(quarter[1],('一二三四'.index(quarter[2])+1)*3)
    # The first table is the stated single quarter; later half-year cumulative
    # tables must never be mixed into that quarter.
    data={}
    for row in rows:
        if len(row)<5 or not clean(row[1]).isdigit():continue
        line=int(clean(row[1]))
        if line==1 and data:break
        if line in SAFE_ROWS.values():data[line]=row
    output=[]
    for (code,line),label in zip(SAFE_ROWS.items(),SAFE_NAMES):
        if line in data:
            output.append(fact(201,code,clean(data[line][3]),end,published,label+'（亿美元，BPM6单季）'))
    if not output:raise ValueError('SAFE financial account observations absent')
    return output


def pboc_credit(raw):
    reader=PdfReader(io.BytesIO(raw))
    if len(reader.pages)>20:raise ValueError('Unexpected credit document size')
    text='\n'.join(page.extract_text(extraction_mode='layout') or '' for page in reader.pages)
    if '金融机构人民币信贷收支表' not in clean(text) or '存款类金融机构人民币' in clean(text) or 'Unit:100 Million Yuan' not in text:raise ValueError('Wrong credit currency/institution/unit')
    dates=[];data=[]
    for line in text.splitlines():
        if not dates:
            dates=re.findall(r'20\d{2}\.\d{2}',line)
            continue
        # Publishers leave future months blank and omit trailing decimal zeroes.
        # Only the right-hand numeric block is data; numbered labels are not.
        values=re.search(r'(?<![\d.])(-?\d+(?:\.\d+)?(?:\s+-?\d+(?:\.\d+)?){1,11})\s*$',line)
        if values:data.append(values[1].split())
        if '资金运用总计' in line:break
    codes=list(labels(199))
    lengths={len(row) for row in data}
    if len(data)!=len(codes) or len(lengths)!=1 or not 1<=next(iter(lengths))<=len(dates):raise ValueError('Credit hierarchy/columns changed')
    if len(set(dates))!=len(dates) or len({month[:4] for month in dates})!=1:raise ValueError('Credit periods changed')
    return [fact(199,code,value,end_month(*month.split('.'))) for code,values in zip(codes,data) for month,value in zip(dates,values)]


def sia(raw):
    _,text,_,_,_=document(raw)
    if 'three-month moving average' not in text:raise ValueError('SIA averaging convention absent')
    match=re.search(r'Global sales were \$([\d.]+) billion during the month of ([A-Z][a-z]+) (20\d{2})',text)
    if not match:raise ValueError('SIA actual global sale absent')
    from datetime import datetime
    amount,month,year=match.groups();end=end_month(year,datetime.strptime(month,'%B').month)
    release=re.search(r'([A-Z][a-z]+)\.? (\d{1,2}), (20\d{2})',text)
    published=None
    if release:
        try:published=datetime.strptime(' '.join(release.groups()),'%b %d %Y').date().isoformat()
        except ValueError:pass
    return [fact(213,'150011009',number(amount)*1000,end,published,'全球半导体销售额：3个月移动平均（百万美元）')]


def bis_csv(raw,currency):
    codes={'CA':('150010008','加拿大广义名义有效汇率'),'SE':('150010054','瑞典广义名义有效汇率')}
    if currency not in codes:raise ValueError('Unknown BIS country')
    stream=io.StringIO(raw.decode('utf-8-sig'));reader=csv.DictReader(stream)
    source='NBCABIS' if currency=='CA' else 'NBSEBIS'
    if reader.fieldnames!=['observation_date',source] and reader.fieldnames!=['DATE',source]:raise ValueError('Wrong BIS FRED series')
    code,label=codes[currency];result=[]
    for row in reader:
        if row[source] in {'','.','NA'}:continue
        when=date.fromisoformat(row.get('observation_date',row.get('DATE')))
        result.append(fact(212,code,row[source],end_month(when.year,when.month),label=label+'（2020=100）'))
    if not result:raise ValueError('Empty BIS observation')
    return result


def tic(raw):
    text=raw.decode('utf-8-sig')
    if 'Millions of dollars' not in text:raise ValueError('TIC unit changed')
    lines=text.splitlines();index=next((i for i,line in enumerate(lines) if line.startswith('country\tcountry_code\tdate\t')),None)
    if index is None:raise ValueError('TIC schema changed')
    reader=csv.DictReader(io.StringIO('\n'.join(lines[index:])),delimiter='\t');result=[]
    for row in reader:
        if row.get('country_code')!='99996' or clean(row['country']).lower()!='grandtotal':continue
        if not re.fullmatch(r'20\d{2}-\d{2}',row.get('date') or ''):continue
        if not re.fullmatch(r'-?\d+(?:\.\d+)?',row.get('for_lt_treas_net') or ''):continue
        year,month=row['date'].split('-')
        result.append(fact(211,'150011007',row['for_lt_treas_net'],end_month(year,month),label='外国及国际组织净买入美国长期国债（百万美元，不含Bills）'))
    if not result:raise ValueError('TIC aggregate country record absent')
    return result


def etf_flows(body,master):
    data=body.get('data') or {}
    if body.get('rc')!=0 or data.get('code')!=master['code'] or str(data.get('market'))!={'SH':'1','SZ':'0'}[master['market']]:raise ValueError('ETF flow identity mismatch')
    result=[]
    for line in data.get('klines',[]):
        fields=line.split(',')
        if len(fields)!=15:raise ValueError('ETF flow fields changed')
        when=date.fromisoformat(fields[0]).isoformat()
        main,large,superlarge=number(fields[1]),number(fields[4]),number(fields[5])
        if abs(main-large-superlarge)>max(Decimal(10),abs(main)*Decimal('.00001')):raise ValueError('ETF flow net components mismatch')
        result.append(record(when,dict(fundCode=master['code'],fundName=master['name'],pubDate=when,mainNetInflowAmount=float(main/10000))))
    if not result:raise ValueError('ETF flow empty')
    return result


def national(n,raw):
    _,text,title,rows,published=document(raw)
    if not published:raise ValueError('National release absent')
    period=re.search(r'(20\d{2})年\s*(\d{1,2})月份(?:及|主要)',clean(text))
    if not period:raise ValueError('Explicit national observation month absent')
    end=end_month(*period.groups());output=[]
    if n==195:
        mapping={'八、进出口总额（亿元）':['110081729','110081749','110183587','110183586'],
                 '出口额':['110127295','110006286','110183585','110183584'],
                 '进口额':['110005221','110005222','110183583','110183582']}
        found={}
        for row in rows:
            name=clean(row[0]) if row else ''
            if name in mapping and len(row)==5:
                found[name]=row
                output.extend(fact(n,code,clean(value),end,published) for code,value in zip(mapping[name],row[1:]))
        if set(found)!=set(mapping) or '进出口数据来源于海关总署' not in clean(text):raise ValueError('Customs source/columns absent')
        export,imports=found['出口额'],found['进口额']
        output.extend([fact(n,'210032348',number(clean(export[1]))-number(clean(imports[1])),end,published),
                       fact(n,'210032347',number(clean(export[3]))-number(clean(imports[3])),end,published)])
    elif n==205:
        for row in rows:
            if row and clean(row[0])=='九、全国城镇调查失业率（%）' and len(row)==5:
                output.append(fact(n,'110208050',clean(row[1]),end,published))
    else:raise ValueError('Unknown national indicator')
    unique={row['key']:row for row in output}
    if not unique:raise ValueError('National facts absent')
    return list(unique.values())


def employment(raw):
    _,text,title,_,published=document(raw);flat=clean(text)
    year=re.search(r'(20\d{2})年',title)
    period=re.search(r'1[-—至](\d{1,2})月',flat)
    if not year or not period:raise ValueError('Employment period missing')
    end=end_month(year[1],period[1]);output=[]
    for code,label in [('191000370','城镇新增就业'),('191000371','城镇失业人员再就业人数'),('191000372','就业困难人员就业')]:
        match=re.search(label+r'(?:为|达)?([\d.]+)万人',flat)
        if match:output.append(fact(205,code,match[1],end,published))
    unemployment=re.search(r'(\d{1,2})月份城镇调查失业率为([\d.]+)%',flat)
    if unemployment and int(unemployment[1])==int(period[1]):output.append(fact(205,'110208050',unemployment[2],end,published))
    groups=[('城镇职工基本养老保险',('110417604','110417605','110417606')),
            ('城乡居民基本养老保险',('110417607','110417608','110417609')),
            ('失业保险',('110417610','110417612','110417611')),('工伤保险',('110417613','110417615','110417614'))]
    for index,(name,codes) in enumerate(groups):
        match=re.search(name+r'参保人数(?:为|达到)?([\d.]+)万人[。；，,](.{0,100})',flat)
        if not match:continue
        output.append(fact(205,codes[0],match[1],end,published))
        tail=match[2]
        for code,label in zip(codes[1:],['基金收入','支出']):
            value=re.search(label+r'([\d.]+)亿元',tail)
            if value:output.append(fact(205,code,value[1],end,published))
    if not output:raise ValueError('No explicit employment/insurance values')
    return output


def bis_sdmx(raw,country):
    from lxml import etree
    tree=etree.fromstring(raw,parser=etree.XMLParser(resolve_entities=False,no_network=True))
    series=tree.xpath('//*[local-name()="Series"]')
    if len(series)!=1:raise ValueError('BIS series identity absent')
    source=series[0]
    if any(source.get(key)!=value for key,value in {'FREQ':'M','EER_TYPE':'N','EER_BASKET':'B','REF_AREA':country,'COLLECTION':'A'}.items()):raise ValueError('BIS scope/frequency changed')
    code,label={'CA':('150010008','加拿大广义名义有效汇率（2020=100）'),'SE':('150010054','瑞典广义名义有效汇率（2020=100）')}[country]
    result=[]
    for obs in source:
        if obs.get('OBS_STATUS') not in {'A','P'} or obs.get('OBS_VALUE') is None:continue
        year,month=obs.get('TIME_PERIOD','').split('-')
        result.append(fact(212,code,obs.get('OBS_VALUE'),end_month(year,month),label=label))
    if not result:raise ValueError('No BIS public observations')
    return result


def steo_tight(raw):
    import openpyxl,zipfile
    from datetime import datetime
    archive=zipfile.ZipFile(io.BytesIO(raw))
    if sum(item.file_size for item in archive.infolist())>12000000:raise ValueError('Workbook expanded budget')
    drawings=''.join(archive.read(name).decode() for name in archive.namelist() if name.startswith('xl/drawings/') and name.endswith('.xml'))
    if 'Monthly U.S. tight oil production by formation' not in drawings or 'million barrels per day' not in drawings:raise ValueError('STEO figure/unit changed')
    workbook=openpyxl.load_workbook(io.BytesIO(raw),read_only=True,data_only=True);rows=list(workbook.active.values)
    vintage=re.search(r'Short-Term Energy Outlook, ([A-Z][a-z]+) (20\d{2})',str(rows[1][0]))
    if not vintage:raise ValueError('STEO vintage absent')
    cutoff=datetime.strptime(' '.join(vintage.groups()),'%B %Y').date()
    headers=['Permian','Bakken','Eagle Ford','Niobrara-Codell','Austin Chalk','Mississippian','Woodford','Rest of U.S. L48']
    head=next((index for index,row in enumerate(rows) if list(row[1:9])==headers),None)
    if head is None:raise ValueError('STEO formation partition changed')
    output=[]
    for row in rows[head+1:]:
        when=row[0]
        if not isinstance(when,datetime) or when.date()>=cutoff:continue
        values=[number(value) for value in row[1:9]]
        if len(values)!=8 or any(value<0 for value in values):raise ValueError('STEO formation data changed')
        total=sum(values)
        if total<=0:raise ValueError('STEO unobserved zero placeholder')
        output.append(fact(216,'150011054',total,end_month(when.year,when.month),label='美国致密油历史估计产量（百万桶/日；'+vintage[0]+')'))
    if not output:raise ValueError('No historical STEO tight oil observations')
    return output


SAFE_PATHS=['2.2','asset-total','liability-total','2.2.1.1','2.2.1.1.1','2.2.1.1.1.1','2.2.1.1.1.2',
 '2.2.1.1.2','2.2.1.1.2.1','2.2.1.1.2.2','2.2.1.2','2.2.1.2.1','2.2.1.2.1.1','2.2.1.2.1.2',
 '2.2.1.2.2','2.2.1.2.2.1','2.2.1.2.2.2','2.2.1.3','2.2.1.3.1','2.2.1.3.2','2.2.1.4','2.2.1.4.1',
 '2.2.1.4.1.2','2.2.1.4.1.3','2.2.1.4.1.5','2.2.1.4.2','2.2.1.4.2.2','2.2.1.4.2.3','2.2.1.4.2.5','2.2.2']
SAFE_LABELS=['金融账户差额','金融账户资产','金融账户负债','直接投资差额','直接投资资产','直接投资资产股权','直接投资资产债务工具',
 '直接投资负债','直接投资负债股权','直接投资负债债务工具','证券投资差额','证券投资资产','证券投资资产股权','证券投资资产债券',
 '证券投资负债','证券投资负债股权','证券投资负债债券','金融衍生工具差额','金融衍生工具资产','金融衍生工具负债',
 '其他投资差额','其他投资资产','其他投资资产货币和存款','其他投资资产贷款','其他投资资产贸易信贷',
 '其他投资负债','其他投资负债货币和存款','其他投资负债贷款','其他投资负债贸易信贷','储备资产差额']


def safe_full(raw,published):
    import openpyxl,zipfile
    zipped=zipfile.ZipFile(io.BytesIO(raw))
    if sum(x.file_size for x in zipped.infolist())>30000000:raise ValueError('SAFE workbook expanded size')
    workbook=openpyxl.load_workbook(io.BytesIO(raw),read_only=True,data_only=True)
    if '季度BOP（美元）' not in workbook.sheetnames:raise ValueError('SAFE USD quarterly sheet absent')
    rows=list(workbook['季度BOP（美元）'].values)
    if clean(rows[2][0])!='单位:亿美元':raise ValueError('SAFE USD unit changed')
    header=rows[3];periods={i:end_month(value[:4],int(value[-1])*3) for i,value in enumerate(header) if isinstance(value,str) and re.fullmatch(r'20\d{2}Q[1-4]',value)}
    indexed={}
    for i,row in enumerate(rows):
        if not row[0]:continue
        match=re.match(r'^([\d.]+)(?=[\u3400-\u9fff])',clean(row[0]))
        if match:indexed[match[1]]=row
        if clean(row[0])=='2.2金融账户':
            if clean(rows[i+1][0])!='资产' or clean(rows[i+2][0])!='负债':raise ValueError('SAFE financial account hierarchy changed')
            indexed['asset-total']=rows[i+1];indexed['liability-total']=rows[i+2]
    if set(SAFE_PATHS)-set(indexed):raise ValueError('SAFE financial categories missing')
    output=[]
    for index,(path,label) in enumerate(zip(SAFE_PATHS,SAFE_LABELS),1):
        code=str(110349000+index);row=indexed[path]
        for column,period in periods.items():
            value=row[column]
            if value is None or value=='/':continue
            output.append(fact(201,code,value,period,published,label+'（亿美元，BPM6单季）'))
    if not output:raise ValueError('SAFE quarterly observations absent')
    return output


def bundesbank(raw):
    text=raw.decode('utf-8-sig')
    lines=text.splitlines();result=[]
    # Official CSV title records are independently checked; a nominal curve or
    # bank-deposit real rate must never share this series contract.
    if not all(value in text for value in ['BBSEI','M.ERZ.GVB.DE._Z.R10XX']):raise ValueError('Bundesbank real ten-year identity absent')
    reader=csv.reader(lines,delimiter=';')
    for row in reader:
        if len(row)<2 or not re.fullmatch(r'20\d{2}-\d{2}',row[0]):continue
        if row[1] in {'','.','-','N/A'}:continue
        year,month=row[0].split('-')
        result.append(fact(214,'150011050',row[1].replace(',','.'),end_month(year,month),label='德国10年期预期实际收益率（%，Bundesbank/Consensus）'))
    if not result:raise ValueError('No official real-yield observations')
    return result
