"""Reference search contract, with explicitly supported governed A-share scope."""
import re
from typing import Literal

from pydantic import Field

from .contracts import PageRequest, PageResponse, Row
from .errors import APIError


class SearchRequest(PageRequest):
    key: str | None=Field(default=None,max_length=80)
    type: Literal['11']


class SearchRow(Row):
    code: str
    shortName: str
    type: Literal['11']='11'
    mkt: Literal['SH','SZ','BJ']


class SearchResponse(PageResponse[SearchRow]):
    totalPage: int
    start: int
    end: int


OPERATIONS=[dict(id='search',name='综合标的搜索',path='/search',upstream='findata',source_path='/stock/search',
                 mapper='search_equity',request=SearchRequest,row=SearchRow,method='GET',response_model=SearchResponse,
                 description='本期支持type=11的治理沪深京人民币A股，按代码或简称做文字包含搜索，key省略或空值列全量，真实总数及相邻页码。其他资产类型、拼音、全称、风险等级和销售状态尚未开放，不以简称冒充全称。')]


def source_params(op,request):
    if op.mapper!='search_equity':return None
    return dict(keyword=request.key or '',page=request.pageNum,page_size=request.pageSize)


def map_response(op,request,body):
    if op.mapper!='search_equity':return None
    if (not isinstance(body,dict) or body.get('source')!='core_instruments'
            or not isinstance(body.get('items'),list) or type(body.get('total')) is not int or body['total']<len(body['items'])
            or type(body.get('page')) is not int or body.get('page')!=request.pageNum
            or type(body.get('page_size')) is not int or body.get('page_size')!=request.pageSize
            or len(body['items'])>request.pageSize):
        raise APIError(503,50302,'搜索来源或分页不符合合同')
    rows=[];seen=set()
    try:
        for raw in body['items']:
            code=raw['code'];market=raw['market'];symbol=raw['symbol'];name=raw['name']
            if (not isinstance(code,str) or not re.fullmatch(r'[0-9]{6}',code) or market not in {'SH','SZ','BJ'}
                    or symbol!=code+'.'+market or symbol in seen or raw.get('currency')!='CNY'
                    or not isinstance(name,str) or not name.strip()
                    or (request.key and request.key.casefold() not in code.casefold()
                        and request.key.casefold() not in name.casefold())):
                raise ValueError('Search identity or keyword mismatch')
            seen.add(symbol)
            rows.append(dict(code=code,shortName=name,type='11',mkt=market))
    except (KeyError,TypeError,ValueError) as exc:
        raise APIError(503,50302,'搜索标的或关键词不符合合同') from exc
    total=body['total'];pages=(total+request.pageSize-1)//request.pageSize
    current=min(request.pageNum,pages)
    end=min(pages,max(5,current+2)) if pages else 0
    start=max(1,end-4) if pages else 0
    return dict(code=0,message='ok',data=rows,pageNum=request.pageNum,pageSize=request.pageSize,totalCount=total,
                totalPage=pages,start=start,end=end)
