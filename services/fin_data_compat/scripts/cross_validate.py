#!/usr/bin/env python3
"""Compare bounded, same-instrument/date samples using two independent API keys.

Credentials come only from environment variables. TLS verification stays on;
curl receives credentials through stdin, never command-line arguments or URLs.
The default report contains comparison results, not complete market responses.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
from urllib.parse import urlencode, urlsplit


def origin(value):
    parts=urlsplit(value)
    if (parts.scheme not in {'http','https'} or not parts.hostname or parts.username or parts.password
            or parts.query or parts.fragment or '\\' in value
            or (parts.scheme=='http' and parts.hostname not in {'localhost','127.0.0.1','::1'})):
        raise ValueError('Use a verified HTTPS origin, or loopback HTTP for local testing')
    return value.rstrip('/')


def fetch(base, key, case):
    if not key or any(char in key for char in '\r\n\0'):
        raise ValueError('Missing or malformed API key')
    path=case['path']
    if not path.startswith('/') or any(char in path for char in '?\\#') or '..' in path:
        raise ValueError('Invalid case path')
    url=origin(base)+path
    method=case['method']
    if method not in {'GET','POST'}:
        raise ValueError('Only declared read API calls are allowed')
    if method=='GET':
        url+='?'+urlencode(case['parameters'])
    config='url = '+json.dumps(url)+'\nheader = '+json.dumps('apiKey: '+key)+'\n'
    command=[shutil.which('curl') or 'curl','--disable','--config','-','--silent','--show-error','--max-time','25',
             '--request',method,'--write-out','\n__HTTP__%{http_code}']
    if method=='POST':
        command+=['--header','Content-Type: application/json','--data-binary',json.dumps(case['parameters'])]
    response=subprocess.run(command,input=config,text=True,capture_output=True,timeout=30,check=False)
    if response.returncode:
        return {'http_status':None,'transport_error':response.returncode}
    text,_,status=response.stdout.rpartition('\n__HTTP__')
    # Defensive even if a provider incorrectly echoes a credential in an error.
    text=text.replace(key,'[REDACTED]')
    try:
        body=json.loads(text)
    except ValueError:
        body=None
    return {'http_status':int(status),'response':body}


def _row(row,case,side):
    if not isinstance(row,dict):
        raise ValueError('Expected a data object')
    aliases=case.get('referenceAliases',{}) if side=='reference' else {}
    result={name:row.get(aliases.get(name,name)) for name in set(case.get('keys',[])+case['fields'])}
    for name in case.get('dateFields',[]):
        if result.get(name) is not None:
            result[name]=str(result[name])[:10]
    for name in case.get('upperFields',[]):
        if result.get(name) is not None:
            result[name]=str(result[name]).upper()
    for name in case.get('numericStringFields',[]):
        if result.get(name) is not None:
            result[name]=str(result[name])
    return result


def _equal(left,right,case):
    if isinstance(left,bool) or isinstance(right,bool):
        return type(left) is type(right) and left==right
    if isinstance(left,(int,float)) and isinstance(right,(int,float)):
        return math.isfinite(left) and math.isfinite(right) and math.isclose(
            left,right,rel_tol=case.get('relativeTolerance',1e-8),abs_tol=case.get('absoluteTolerance',0.01))
    return left==right


def compare(case,reference,platform):
    for side,result in [('reference',reference),('platform',platform)]:
        body=result.get('response')
        if result.get('http_status')!=200 or not isinstance(body,dict) or body.get('code')!=0:
            return dict(status=side+'_unavailable',http_status=result.get('http_status'),
                        business_code=body.get('code') if isinstance(body,dict) else None)
    left,right=reference['response'].get('data'),platform['response'].get('data')
    if case.get('scalar'):
        return dict(status='matched' if _equal(left,right,case) else 'different',matched_samples=1)
    if isinstance(left,dict) and isinstance(right,dict):
        left,right=[left],[right]
    if not isinstance(left,list) or not isinstance(right,list):
        return dict(status='shape_mismatch')
    keys=case.get('keys',[])
    def indexed(rows,side):
        result={}
        for item in rows:
            filters=case.get('referenceFilters' if side=='reference' else 'platformFilters',{})
            if isinstance(item,dict) and any(item.get(field)!=value for field,value in filters.items()):
                continue
            row=_row(item,case,side);key=tuple(row.get(name) for name in keys)
            if (keys and any(value is None for value in key)) or key in result:
                raise ValueError('Missing or duplicate comparison identity')
            result[key]=row
        return result
    try:
        a,b=indexed(left,'reference'),indexed(right,'platform')
    except (ValueError,TypeError):
        return dict(status='shape_mismatch')
    common=a.keys() & b.keys()
    differences=[]
    for key in sorted(common):
        for field in case['fields']:
            if not _equal(a[key].get(field),b[key].get(field),case):
                differences.append(dict(identity=list(key),field=field,reference=a[key].get(field),platform=b[key].get(field)))
    missing=dict(reference_only=len(a.keys()-b.keys()),platform_only=len(b.keys()-a.keys()))
    status=('different' if differences else 'no_overlap' if not common else
            'matched_with_coverage_difference' if any(missing.values()) else 'matched')
    return dict(status=status,matched_samples=len(common),**missing,differences=differences)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cases',type=Path,default=Path(__file__).resolve().parents[1]/'contracts/cross_validation_cases.json')
    parser.add_argument('--reference-origin',default='https://data-api.investoday.net/data')
    parser.add_argument('--platform-origin',required=True,help='Public platform origin plus /api/compat/v1')
    parser.add_argument('--case',action='append',default=[])
    parser.add_argument('--max-cases',type=int,default=20)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    reference_key=os.getenv('INVESTODAY_API_KEY','');platform_key=os.getenv('COMPAT_API_KEY','')
    if not reference_key or not platform_key:
        parser.error('Set INVESTODAY_API_KEY and COMPAT_API_KEY in the process environment')
    origin(args.reference_origin);origin(args.platform_origin)
    cases=json.loads(args.cases.read_text())['cases']
    cases=[case for case in cases if not args.case or case['id'] in args.case]
    if not cases or not 1<=len(cases)<=min(args.max_cases,50):
        parser.error('Select one to max-cases declared cases (hard maximum 50)')
    results=[]
    for case in cases:
        reference=fetch(args.reference_origin,reference_key,case)
        platform=fetch(args.platform_origin,platform_key,case)
        result=dict(id=case['id'],parameters=case['parameters'],**compare(case,reference,platform))
        results.append(result)
        print(json.dumps({'id':case['id'],'status':result['status'],'matched_samples':result.get('matched_samples')},ensure_ascii=False))
    output=dict(reference_origin=args.reference_origin,platform_origin=args.platform_origin,results=results,
                note='Only declared sample fields are compared. This is not a completeness or production-freshness attestation.')
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(output,ensure_ascii=False,indent=2)+'\n')
    return int(any(row['status']!='matched' for row in results))


if __name__=='__main__':
    raise SystemExit(main())
