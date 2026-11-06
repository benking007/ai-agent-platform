"""Resolve real legacy SW history or explicitly current SW2021 observations.

Parent links are taxonomy facts, not evidence that L3 entry dates also apply to
L1/L2. Current financial cohorts carry no fabricated effective dates.
"""
from __future__ import annotations
from datetime import date,datetime
from zoneinfo import ZoneInfo
import hashlib,json,time
from open_products.supplementary_cache import _rows


def today():return datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()


def missing(error):return 'no such table' in str(error).lower() or "doesn't exist" in str(error).lower() or getattr(error,'args',())[0:1]==(1146,)


class IndustryUnavailable(ValueError):pass


class CurrentIndustry:
 def __init__(self,conn):self.conn=conn;self.nodes=None;self.raw_dictionary=None;self.members={};self.physical=None;self.governed=None;self.by_symbol=None

 def dictionary(self):
  if self.nodes is not None:return self.nodes
  from core.open_platform_bootstrap import classification
  try:raw=classification(self.conn,'SW2021')
  except Exception as exc:
   if missing(exc):raise IndustryUnavailable('Current SW2021 dictionary not collected') from exc
   raise IndustryUnavailable('Latest SW2021 taxonomy is unverified') from exc
  physical=_rows(self.conn,"SELECT id,code,name,level,parent_id FROM core_industry_classification WHERE standard='SW2021'")
  self.raw_dictionary=raw;nodes={row['id']:dict(row) for row in physical};by_code={(row['level'],str(row['code'])):row for row in physical}
  if len(raw)!=len(physical):raise IndustryUnavailable('Current dictionary completeness changed')
  for source in raw:
   level=int(source['level'][1:]);row=by_code.get((level,str(source['industry_code'])))
   if not row or row['name']!=source['industry_name']:raise IndustryUnavailable('Dictionary identity/content mismatch')
   parent=nodes.get(row['parent_id'])
   if level>1 and (not parent or parent['level']!=level-1 or str(parent['code'])!=str(source['parent_code'])):raise IndustryUnavailable('Unverified parent taxonomy')
   if level==1 and row['parent_id'] is not None:raise IndustryUnavailable('Cyclic/invalid taxonomy root')
   nodes[row['id']]['index_code']=source['index_code']
  self.nodes=nodes;return nodes

 def chain(self,identifier):
  nodes=self.dictionary();row=nodes.get(identifier);out=[]
  while row:
   if row['id'] in {x['id'] for x in out}:raise IndustryUnavailable('Cyclic industry hierarchy')
   out.append(row);row=nodes.get(row['parent_id'])
  if not out or sorted(x['level'] for x in out)!=list(range(1,out[0]['level']+1)):raise IndustryUnavailable('Incomplete industry ancestors')
  return list(reversed(out))

 def _leaves(self,group):
  return [node for node in self.dictionary().values() if node['level']==3 and group['id'] in {p['id'] for p in self.chain(node['id'])}]

 def _physical(self):
  if self.physical is None:
   rows=_rows(self.conn,"SELECT m.industry_id,m.instrument_id,m.effective_date,m.expire_date,i.symbol,i.code,i.name FROM core_instrument_industry_map m JOIN core_instruments i ON i.id=m.instrument_id WHERE m.standard='SW2021' AND m.level=3 AND i.instrument_type='equity' AND i.governance_flag='active' AND i.is_index=0 AND i.market IN ('SH','SZ','BJ') AND i.currency='CNY' AND m.effective_date<=%s AND (m.expire_date IS NULL OR m.expire_date>=%s) LIMIT 20001",(today(),today()))
   if len(rows)>20000:raise IndustryUnavailable('Current membership budget exceeded')
   self.physical=rows;self.by_symbol={}
   for row in rows:self.by_symbol.setdefault(row['symbol'],[]).append(row)
  return self.physical

 def leaf_members(self,leaf):
  key=leaf['index_code']
  if key in self.members:return self.members[key]
  batch=_rows(self.conn,"SELECT * FROM open_base_snapshot WHERE dataset='index_member_all:SW2021' AND scope_key=%s ORDER BY observed_at DESC,batch_id DESC LIMIT 1",(key,))
  if not batch:raise IndustryUnavailable('A descendant L3 population has not been collected')
  header=batch[0]
  if header['valid_until']<=time.time() or hashlib.sha256(header['payload_json'].encode()).hexdigest()!=header['payload_hash']:raise IndustryUnavailable('Latest L3 population expired/corrupted')
  raw=json.loads(header['payload_json'])
  if type(header['row_count']) is not int or len(raw)!=header['row_count']:raise IndustryUnavailable('L3 source count mismatch')
  expected={}
  for row in raw:
   if row.get('l3_code')!=key:raise IndustryUnavailable('Wrong L3 source identity')
   if row.get('is_new')!='Y':continue
   symbol=row['ts_code'];begin=date.fromisoformat(str(row['in_date'])).isoformat();end=date.fromisoformat(str(row['out_date'])).isoformat() if row.get('out_date') else None
   if begin>today() or end is not None and end<today():continue
   if symbol in expected:raise IndustryUnavailable('Ambiguous latest L3 member')
   expected[symbol]=(begin,end)
  physical=[]
  for row in self._physical():
   if row['industry_id']!=leaf['id']:continue
   dates=(str(row['effective_date'])[:10],str(row['expire_date'])[:10] if row['expire_date'] else None)
   # A newer complete source may revise the membership's dates or remove it.
   # Retained canonical history is not a second current observation.
   if expected.get(row['symbol'])==dates:physical.append(row)
  if self.governed is None:self.governed={r['symbol'] for r in _rows(self.conn,"SELECT symbol FROM core_instruments WHERE instrument_type='equity' AND governance_flag='active' AND is_index=0 AND currency='CNY' AND market IN ('SH','SZ','BJ')")}
  if {row['symbol'] for row in physical}!=set(expected)&self.governed:raise IndustryUnavailable('Current population mapping is incomplete')
  self.members[key]=physical;return physical

 def levels(self,symbol,as_of,required_level=None):
  legacy=_rows(self.conn,"SELECT c.id,c.code,c.name,c.level,m.effective_date,m.expire_date FROM core_industry_classification c JOIN core_instrument_industry_map m ON m.industry_id=c.id JOIN core_instruments i ON i.id=m.instrument_id WHERE i.symbol=%s AND m.standard='SW' AND c.standard='SW' AND m.level=c.level AND m.effective_date<=%s AND (m.expire_date IS NULL OR m.expire_date>=%s) ORDER BY c.level",(symbol,as_of,as_of))
  if legacy and (required_level is None or any(row['level']==required_level for row in legacy)):
   if len({row['level'] for row in legacy})!=len(legacy):raise IndustryUnavailable('Ambiguous legacy SW levels')
   return legacy
  if as_of!=today():
   # Do not relabel today's parent chain as an historical effective membership.
   return []
  if not self._physical():return []
  nodes=self.dictionary();found=[]
  for member in self.by_symbol.get(symbol,[]):
   leaf=nodes.get(member['industry_id'])
   if leaf is None or leaf['level']!=3:raise IndustryUnavailable('Unverified L3 identity')
   if any(row['symbol']==symbol for row in self.leaf_members(leaf)):found.append(leaf)
  if not found:return []
  if len(found)!=1:raise IndustryUnavailable('Ambiguous current L3 classification')
  return [{**row,'population_as_of':today(),'membership_basis':'current-SW2021-observation'} for row in self.chain(found[0]['id'])]

 def population(self,master,industry_code,level=None):
  groups=self.levels(master['symbol'],today(),level) if master else [row for row in self.dictionary().values() if row['code']==industry_code]
  groups=[row for row in groups if row.get('membership_basis')=='current-SW2021-observation' or not master]
  if level is not None:groups=[g for g in groups if g['level']==level]
  groups=[{**row,'population_as_of':today(),'membership_basis':'current-SW2021-observation'} for row in groups]
  if not groups:raise IndustryUnavailable('No observed current industry population')
  mappings=[];complete_groups=[]
  for group in groups:
   seen=set();group_members=[]
   try:
    for leaf in self._leaves(group):
     for member in self.leaf_members(leaf):
      if member['instrument_id'] in seen:raise IndustryUnavailable('Conflicting descendant current membership')
      seen.add(member['instrument_id'])
      group_members.append({**member,'industry_id':group['id'],'effective_date':None,'expire_date':None,
                       'current_population':True,'population_as_of':today(),'membership_basis':'current-SW2021-observation'})
   except IndustryUnavailable:
    if level is not None:raise
    continue
   if group_members:complete_groups.append(group);mappings.extend(group_members)
  if not complete_groups:raise IndustryUnavailable('No fully verified current financial denominator')
  return complete_groups,mappings
