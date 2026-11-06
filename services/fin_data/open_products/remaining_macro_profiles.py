"""Finite native macro profiles; source-specific fields never inferred at request time."""
from __future__ import annotations

from copy import deepcopy
import re
from . import supplementary_cache as cache
from .contracts import compile_model,request_schema

NUMBERS={192,194,195,197,198,199,201,205,209,210,211,212,213,214,215,216}
ENTRIES={n:cache.reviewed.ENTRIES['api-'+str(n)] for n in NUMBERS}
PROFILES={}
for number,entry in ENTRIES.items():
    schema=deepcopy(entry['responseSchema']['properties']['data']['items'])
    request=compile_model('RemainingMacroRequest'+str(number),request_schema(entry))
    row=compile_model('RemainingMacroRow'+str(number),schema,response=True)
    props=schema['properties']
    observed=next((key for key in ('endDt','endDate','pubDate') if key in props),None)
    measure=('mainNetInflowAmount',) if number==209 else ('peTtm',) if number==210 else ('dataVal',) if 'dataVal' in props else ('dataValue',)
    allowed={}
    for selector in ('indCodes','indicatorCodes','indexCodes'):
        spec=entry['requestSchema'].get('properties',{}).get(selector)
        if spec:
            values=set(re.findall(r'(?<!\d)\d{9}(?=代表)',spec.get('description','')))
            if values:allowed[selector]=values
    if number==210:allowed={'marketName':{'China'}}
    PROFILES[number]={'request':request,'row':row,'date':observed,'measures':measure,'allowed':allowed}
    if allowed and number not in {209,210}:PROFILES[number]['indicator_selector']=next(iter(allowed))
    if number==209:PROFILES[number]['scope']=('fund','fundCode','fundCodes')
    if number==210:PROFILES[number]['scope']=('market','marketName','marketNames')
# Native, explicit adjudications of corrupt/truncated supplier metadata are
# documented alongside the untouched reference. SAFE code labels are verified
# independently by the source adapter rather than inferred from this enum.
PROFILES[201]['allowed']={'indicatorCodes':{str(110349000+i) for i in range(1,31)}}
PROFILES[201]['indicator_selector']='indicatorCodes'
PROFILES[194]['allowed']={'indCodes':{'110115280','110114481','110114479','110114672'}}
PROFILES[214]['allowed']={'indexCodes':{'150011050'}}
PROFILES[213]['allowed']={'indexCodes':{'150011009'}}
PROFILES[216]['allowed']={'indexCodes':{'150011054'}}
cache.register(PROFILES)
