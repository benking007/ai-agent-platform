"""Existing persisted text facts, without fabricated sentiment, full text or vectors."""
from datetime import date, datetime, time
from zoneinfo import ZoneInfo
import json
from pydantic import Field,model_validator
from .catalog_source import reference_catalog
from .contracts import PageRequest
from .reference_models import compile_model
from .errors import APIError


class NewsRequest(PageRequest):
    beginTime:datetime|None=None
    endTime:datetime|None=None
    title:str|None=Field(None,max_length=200)
    @model_validator(mode='after')
    def local_time(self):
        for value in (self.beginTime,self.endTime):
            if value and (value.tzinfo is not None or value.microsecond):raise ValueError('time must use Shanghai wall time to seconds')
        return self


class TextRequest(PageRequest):
    beginDate:date|None=None
    endDate:date|None=None
    stockCode:str|None=Field(None,pattern=r'^\d{6}(?:\.(?:SH|SZ|BJ))?$')


class ResearchRequest(TextRequest):
    institutionCode:str|None=Field(None,max_length=64)
    @model_validator(mode='after')
    def selector(self):
        if not self.stockCode and not self.institutionCode:raise ValueError('stockCode or institutionCode required')
        return self


class AnnouncementRequest(TextRequest):
    title:str|None=Field(None,max_length=200)
    announcementId:int|None=Field(None,ge=1,le=2147483647)


class InstitutionsRequest(PageRequest):
    institutionName:str|None=Field(None,max_length=100)


SPEC={160:('news',NewsRequest,{'date','newsId','title','summary'}),
      162:('research',ResearchRequest,{'date','reportId','title','author','institutionName'}),
      163:('institutions',InstitutionsRequest,{'institutionCode','institutionName'}),
      168:('announcements',AnnouncementRequest,{'date','announcementId','guid','stockCode','title','attachmentUrl'})}
OPERATIONS=[]
for entry in reference_catalog()['operations']:
    if entry['number'] not in SPEC:continue
    kind,request,fields=SPEC[entry['number']]
    raw=entry['responseSchema']['properties']['data']['items']
    row=compile_model('NativeTextRow'+str(entry['number']),{'type':'object','properties':{k:v for k,v in raw['properties'].items() if k in fields}},response=True)
    OPERATIONS.append(dict(id=entry['operationId'],name=entry['title'],path=entry['path'],method=entry['method'],upstream='findata',
        source_path='/text-products/'+kind,mapper='native_text_'+kind,request=request,row=row,
        description='读取独立采集的官方滚动快讯、经批次核验的研报元数据/机构字典和公告目录。默认只展示实际已归档窗口，快讯保留连续6小时；显式日期超出归档范围时不可用。机构为已观察研报的发布者集合，不冒充全球全部机构。支持本页字段与筛选子集。公告ID为本平台记录ID；摘要不冒充全文，未生成舆情、实体相关性或向量结果。'))


def example_for(op):
    if not op.mapper.startswith('native_text_'):return None
    if op.mapper=='native_text_news':
        return {'pageNum':1,'pageSize':100,'beginTime':'2026-01-05 00:00:00','endTime':'2026-01-09 23:59:59'}
    if op.mapper=='native_text_institutions':
        return {'pageNum':1,'pageSize':100}
    if op.mapper=='native_text_announcements':
        # Same single-symbol window the canonical announcement test requests.
        return {'pageNum':1,'pageSize':100,'stockCode':'000001.SZ','beginDate':'2026-01-01','endDate':'2026-01-06'}
    return {'pageNum':1,'pageSize':100,'stockCode':'000001.SZ','beginDate':'2026-01-05','endDate':'2026-01-09'}


def source_params(op,request):
    if not op.mapper.startswith('native_text_'):return None
    start=getattr(request,'beginTime',getattr(request,'beginDate',None))
    end=getattr(request,'endTime',getattr(request,'endDate',None))
    if end and start and start>end:raise APIError(400,40001,'日期窗口有误')
    values=dict(page=request.pageNum,page_size=request.pageSize)
    if start is not None:values['start']=start.isoformat(sep=' ') if isinstance(start,datetime) else start.isoformat()
    if end is not None:values['end']=end.isoformat(sep=' ') if isinstance(end,datetime) else end.isoformat()
    for public,private in (('stockCode','stock_code'),('institutionCode','institution'),('title','title'),('announcementId','record_id')):
        value=getattr(request,public,None)
        if value is not None:values[private]=value
    if getattr(request,'institutionName',None):values['title']=request.institutionName
    return values


def map_response(op,request,body):
    if not op.mapper.startswith('native_text_'):return None
    try:
        if body['source']!='native_text_v1' or body['kind']!=op.mapper.removeprefix('native_text_'):raise ValueError('source')
        if getattr(request,'stockCode',None):
            security=body['security'];code=request.stockCode
            if not isinstance(security,dict) or not isinstance(security.get('symbol'),str) or security['code']!=code.split('.')[0] or security['symbol'].split('.')[0]!=security['code']:raise ValueError('security identity')
            if '.' in code and security['symbol']!=code:raise ValueError('security exchange mismatch')
        total=body['total'];page=request.pageNum;size=request.pageSize
        if type(total) is not int or total<0 or body['page']!=page or body['page_size']!=size or len(body['items'])!=min(size,max(0,total-(page-1)*size)):raise ValueError('pagination')
        data=[]
        for row in body['items']:
            if getattr(request,'stockCode',None) and row.get('stockSymbol') and row['stockSymbol']!=body['security']['symbol']:raise ValueError('stock symbol mismatch')
            selected={k:v for k,v in row.items() if k in op.row.model_fields}
            # Reference news IDs are strings, while the local stable record key
            # is numeric. This is identifier formatting, never a financial unit.
            if 'newsId' in selected:selected['newsId']=str(selected['newsId'])
            if not selected.get('title') and not selected.get('institutionName'):raise ValueError('empty title/name')
            if getattr(request,'stockCode',None) and row.get('stockCode')!=body['security']['code']:raise ValueError('stock mismatch')
            if getattr(request,'announcementId',None) and row.get('announcementId')!=request.announcementId:raise ValueError('record mismatch')
            data.append(op.row.model_validate(selected).model_dump(mode='json',exclude_none=True))
        return dict(code=0,message='ok',data=data,pageNum=page,pageSize=size,totalCount=total)
    except (ValueError,TypeError,KeyError) as exc:raise APIError(503,50302,'文本数据校验未通过') from exc


def project(mapper,row):return None
