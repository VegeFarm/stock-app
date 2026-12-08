"""천원의 장보기 V1: parsing, persistent configuration, stock allocation."""
import json
import os
import re
import tempfile
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP
from pathlib import Path
from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

PREFIX = '상품 골라담기'
MARKET_LABEL = '천원의장보기'
NORMAL_LABEL = '채소팜상품'
CATEGORIES = ['샐러드·쌈채소', '생허브·시트러스', '요리채소·가니쉬']
UNITS = ('g','통','개','팩','봉','단','박스')
SPEC = re.compile(r'(\d+(?:,\d{3})*(?:\.\d+)?)\s*(kg|g|통|개|팩|봉|단|박스)', re.I)


def is_market(value):
    return str(value or '').strip().startswith(PREFIX)


def option_text(value):
    s = str(value or '').strip()
    if is_market(s):
        s = s[len(PREFIX):].lstrip(' :：')
    return re.sub(r'^\s*\d+\s*[.)]\s*', '', s).strip()


def invoice_kind(value):
    return 'market' if re.sub(r'\s+', '', str(value or '')) == MARKET_LABEL else 'normal'


def spec_amount(value, weight=None):
    """Return (base unit, amount). Only explicit, unambiguous sale specs accepted."""
    s = option_text(value).replace('㎏', 'kg').replace(',', '')
    matches = list(SPEC.finditer(s))
    if len(matches) != 1 or '~' in s:
        raise ValueError(f'판매 규격 확인 필요: {value}')
    n, u = matches[0].groups(); n = Decimal(n); u = u.lower()
    if n <= 0:
        raise ValueError(f'잘못된 판매 규격: {value}')
    if u == 'kg': u,n='g',n*1000
    if weight:
        target=weight_target(weight)
        if u in (weight['unit'],target):
            return target,convert_amount(n,u,target,weight)
    return u, n


def weight_target(rule):
    return rule.get('target','g')


def weight_factor(rule):
    return Decimal(str(rule.get('factor',rule.get('grams'))))


def clean_weight(rule):
    unit=rule['unit']; target=weight_target(rule); factor=weight_factor(rule)
    if unit not in UNITS or target not in UNITS or unit==target or not factor.is_finite() or factor<=0:
        raise ValueError('환산 단위 및 수량 확인 필요')
    if unit!='g' and target=='g' and 'target' not in rule:
        return {'unit':unit,'grams':float(factor)}
    summary=rule.get('summary_unit',target)
    if summary not in (unit,target): raise ValueError('합계 기준 단위 확인 필요')
    return {'unit':unit,'target':target,'factor':float(factor),'summary_unit':summary}


def convert_amount(amount,source,target,rule=None):
    if source==target: return amount
    if not rule: raise ValueError('단위 환산규칙 미등록')
    u,v=rule['unit'],weight_target(rule); f=weight_factor(rule)
    if (source,target)==(u,v): return amount*f
    if (source,target)==(v,u): return amount/f
    raise ValueError(f'단위 환산규칙 불일치: {source} → {target}')


def market_match(value,matcher):
    label,name,_=option_fields(value)
    result=matcher(label)
    if result[1]: return result
    clean=re.sub(r'\([^)]*\)','',name).strip()
    if clean and clean!=label:
        result2=matcher(clean)
        if result2[1]: return result2
    # Exact display-name fallback only; conflicting N rules are not guessed.
    aliases=getattr(matcher,'market_aliases',{})
    choices=aliases.get(re.sub(r'\s+',' ',clean),set())
    if len(choices)==1: return next(iter(choices))
    return result


def config_path():
    from config import DATA_DIR
    return DATA_DIR / 'market_v1.json'


def validate_config(data):
    if not isinstance(data, dict): raise ValueError('설정 형식 오류')
    cats = data.get('categories', {}); ratios = data.get('ratios', {}); weights = data.get('weights', {}); options = data.get('options', [])
    if not all(isinstance(x, dict) for x in (cats, ratios, weights)) or not isinstance(options, list): raise ValueError('설정 형식 오류')
    cats = {str(k): str(v).strip() for k,v in cats.items() if str(v).strip()}
    if any(not v.isdigit() or int(v) <= 0 for v in cats.values()) or len(set(cats.values())) != len(cats): raise ValueError('상품번호는 중복되지 않는 양의 정수여야 합니다.')
    rr = {}
    for k,v in ratios.items():
        d=Decimal(str(v))
        if not d.is_finite() or not 0 <= d <= 100: raise ValueError('일반상품 비율은 0~100입니다.')
        rr[str(k)] = float(d)
    ww = {}
    for k,v in weights.items():
        ww[str(k)] = clean_weight(v)
    oo=[]; seen=set()
    for o in options:
        p=str(o['product']); i=str(o['id']); label=str(o['label']); category=str(o.get('category',''))
        if p not in cats.values() or not i.isdigit() or (p,i) in seen or not label.strip(): raise ValueError('옵션 연결 정보 오류')
        expected_category=next(k for k,v in cats.items() if v==p)
        if category and category!=expected_category: raise ValueError('옵션 카테고리 연결 정보 오류')
        seen.add((p,i)); oo.append({'product':p,'id':i,'label':label,'category':expected_category,'enabled':bool(o.get('enabled',True)), **({'origin':str(o['origin'])} if o.get('origin') else {})})
    return {'version':1,'categories':cats,'ratios':rr,'weights':ww,'options':oo,
            'catalog_updated_at':str(data.get('catalog_updated_at') or ''),
            'catalog_snapshot': validate_snapshot(data.get('catalog_snapshot', oo)),
            'catalog_history': validate_history(data.get('catalog_history', [])),
            'rule_refs': validate_refs(data.get('rule_refs',{}),rr,ww),
            **({'pricing':data['pricing']} if isinstance(data.get('pricing'),dict) else {})}


def option_fields(value):
    label=option_text(value).replace('㎏','kg')
    matches=list(SPEC.finditer(label))
    if len(matches)==1 and '~' not in label:
        m=matches[0]
        name=label[:m.start()].strip() or label
        spec=re.sub(r'\s+', '', m.group(0)).replace(',','')
    else:
        name=label; spec='확인 필요'
    return label,name,spec


def option_key(o):
    return str(o['product']),str(o['id'])


def catalog_snapshot(rows):
    return [{k:o[k] for k in ('product','id','label','category','enabled') if k in o} for o in rows]


def validate_snapshot(rows):
    if not isinstance(rows,list): raise ValueError('상품목록 비교 기록 형식 오류')
    out=[]; seen=set()
    for o in rows:
        p,i=option_key(o); label=str(o['label']); cat=str(o['category'])
        if not p.isdigit() or not i.isdigit() or not label.strip() or not cat or (p,i) in seen:
            raise ValueError('상품목록 비교 기록 오류')
        seen.add((p,i)); out.append({'product':p,'id':i,'label':label,'category':cat,'enabled':bool(o.get('enabled',True))})
    return out


def validate_history(history):
    if not isinstance(history,list): raise ValueError('상품목록 업데이트 기록 형식 오류')
    out=[]
    for h in history[-5:]:
        if not isinstance(h,dict) or not isinstance(h.get('events'),list): raise ValueError('업데이트 기록 오류')
        events=[{k:str(e.get(k,'')) for k in ('type','name','before','after','detail')} for e in h['events']]
        out.append({'at':str(h.get('at','')),'source':str(h.get('source','')),'initial':bool(h.get('initial',False)),'events':events})
    return out


def validate_refs(refs,ratios,weights):
    if not isinstance(refs,dict): raise ValueError('기존 규칙 비교 기록 형식 오류')
    out={'ratios':{},'weights':{}}
    for kind,values in [('ratios',ratios),('weights',weights)]:
        for key,rows in refs.get(kind,{}).items():
            if key not in values: continue
            if not isinstance(rows,list): raise ValueError('규칙 비교 기록 오류')
            clean=[]; seen=set()
            for r in rows:
                p,i=option_key(r)
                if not p.isdigit() or not i.isdigit() or (p,i) in seen: raise ValueError('규칙 비교 옵션번호 오류')
                seen.add((p,i))
                clean.append({**{k:str(r[k]) for k in ('product','id','category','name','spec','display')},'enabled':bool(r.get('enabled',True))})
            out[kind][key]=sorted(clean,key=lambda r:(r['product'],r['id']))
    return out


def catalog_diff(old,new,matcher=None):
    """Compare options, ignoring live stock and the display ordinal. Pair only unambiguous unmatched names."""
    def info(o):
        label,name,spec=option_fields(o['label'])
        return {**o,'name':name,'spec':spec,'clean':label}
    before={option_key(o):info(o) for o in old}; after={option_key(o):info(o) for o in new}
    pairs=[]; events=[]
    for key in sorted(before.keys() & after.keys()): pairs.append((before.pop(key),after.pop(key)))
    for fields in [('category','name'),('name',)]:
        a=defaultdict(list); b=defaultdict(list)
        for k,v in before.items(): a[tuple(v[f] for f in fields)].append(k)
        for k,v in after.items(): b[tuple(v[f] for f in fields)].append(k)
        for k in sorted(a.keys() & b.keys()):
            if len(a[k])==len(b[k])==1: pairs.append((before.pop(a[k][0]),after.pop(b[k][0])))
    def event(kind,a=None,b=None,detail=''):
        o=b or a
        events.append({'type':kind,'name':o['name'],'before': (a['name']+' '+a['spec']+' / '+a['category']) if a else '',
                       'after':(b['name']+' '+b['spec']+' / '+b['category']) if b else '', 'detail':detail})
    for a,b in pairs:
        if a['name']!=b['name']: event('상품명 변경',a,b)
        if a['spec']!=b['spec']: event('규격 변경',a,b)
        if a['category']!=b['category']: event('카테고리 변경',a,b)
        if option_key(a)!=option_key(b): event('옵션번호 변경',a,b,f"{a['product']}/{a['id']} → {b['product']}/{b['id']}")
        if a.get('enabled',True)!=b.get('enabled',True): event('사용여부 변경',a,b,('사용' if a.get('enabled',True) else '미사용')+' → '+('사용' if b.get('enabled',True) else '미사용'))
    for a in before.values(): event('상품 삭제',a)
    for b in after.values(): event('상품 추가',b)
    def category_sets(rows):
        out=defaultdict(set)
        for o in rows:
            label,name,_=option_fields(o['label'])
            if matcher:
                display,ok,_=market_match(o['label'],matcher)
                if ok: name=display
            out[name].add(o['category'])
        return out
    x,y=category_sets(old),category_sets(new)
    for name in sorted(x.keys()|y.keys()):
        a,b=x[name],y[name]
        if a!=b and (len(a)>1 or len(b)>1):
            events.append({'type':'중복 카테고리 변경','name':name,'before':' / '.join(sorted(a)),'after':' / '.join(sorted(b)),'detail':''})
    return events


def rule_fingerprint(rows):
    """Existing Naver option keys only; no generated product identifier."""
    out=[]
    for r in rows:
        label,name,spec=option_fields(r['label'])
        out.append({'product':str(r['product']),'id':str(r['id']),'category':r['category'],
                    'name':name,'spec':spec,'display':r.get('display',''), 'enabled':bool(r.get('enabled',True))})
    return sorted(out,key=lambda r:(r['product'],r['id']))


def rule_links(items, stock_cfg, matcher):
    links={'ratios':defaultdict(list),'weights':defaultdict(list)}
    for group in catalog_groups(items).values():
        if not group[0]['matched']: continue
        display=group[0]['display']
        links['weights'][display].extend(group)
        base,_=resolve_stock_base(display,stock_cfg,matcher)
        if base: links['ratios'][base].extend(group)
    return links


def seed_rule_refs(cfg,items,stock_cfg,matcher):
    links=rule_links(items,stock_cfg,matcher)
    changed=False
    for kind in ('ratios','weights'):
        for key in cfg[kind]:
            if key not in cfg['rule_refs'][kind] and links[kind].get(key):
                cfg['rule_refs'][kind][key]=rule_fingerprint(links[kind][key]); changed=True
    return changed


def remember_rule(cfg,kind,key,rows):
    if rows is None: cfg['rule_refs'][kind].pop(key,None)
    else: cfg['rule_refs'][kind][key]=rule_fingerprint(rows)


def rule_issues(cfg,items,stock_cfg,matcher):
    links=rule_links(items,stock_cfg,matcher); issues=[]
    for kind,title in [('ratios','재고 배분'),('weights','단위 환산')]:
        for key in cfg[kind]:
            rows=links[kind].get(key,[]); ref=cfg['rule_refs'][kind].get(key)
            reasons=[]
            if not rows: reasons.append('현재 상품목록 또는 기존 기준상품과 연결되지 않음')
            elif not any(r['enabled'] for r in rows): reasons.append('사용 중인 옵션 없음')
            if ref is not None and ref!=rule_fingerprint(rows):
                reasons.append('기존 설정 저장 당시와 옵션·규격·상품명·카테고리 또는 사용여부가 달라짐')
            if kind=='ratios' and rows:
                try:
                    specs={spec_amount(r['label']) for r in rows if r['enabled']}
                    if len(specs)>1: reasons.append('장보기 옵션 판매 규격 불일치 — 균등 배분 불가')
                except ValueError: reasons.append('판매 규격 확인 필요')
            if kind=='weights' and rows:
                try:
                    units={spec_amount(r['label'])[0] for r in rows if r['enabled']}
                    if units and not units.issubset({cfg[kind][key]['unit'],weight_target(cfg[kind][key])}): reasons.append('현재 판매 단위와 환산 단위 불일치')
                except ValueError: reasons.append('판매 규격 확인 필요')
            if reasons:
                def describe(values):
                    return ' / '.join(f"{r['display'] or r['name']} {r['spec']} ({r['category']}, {'사용' if r['enabled'] else '미사용'})" for r in values) or '없음'
                issues.append({'kind':kind,'key':key,'규칙':title,'상품명':key,'확인 내용':' / '.join(reasons),
                               '설정 당시':describe(ref) if ref is not None else '비교 기록 없음',
                               '현재':describe(rule_fingerprint(rows))})
    return issues


def allocation_review(cfg,base,display,options,matcher):
    """Guard only explicitly configured allocations; never change normal-only products."""
    items=catalog_items({'options':options},matcher)
    linked=[r for r in items if r['matched'] and r['display']==display]
    current=rule_fingerprint(linked)
    ref=cfg.get('rule_refs',{}).get('ratios',{}).get(base)
    if ref is not None and ref!=current:
        raise ValueError('장보기 옵션 또는 상품명 변경 — 재고 배분 규칙 확인 후 다시 저장 필요')
    keys={option_key(r) for r in linked}
    raw_names={r['name'] for r in current}
    for name,old in cfg.get('rule_refs',{}).get('weights',{}).items():
        if name not in cfg['weights']: continue
        if name==display or keys & {option_key(r) for r in old} or raw_names & {r['name'] for r in old}:
            if name!=display or old!=current:
                raise ValueError('기존 단위 환산규칙 연결 변경 — 확인 필요')
    if display in cfg['weights']:
        units={spec_amount(r['label'])[0] for r in linked if r['enabled']}
        if units and not units.issubset({cfg['weights'][display]['unit'],weight_target(cfg['weights'][display])}):
            raise ValueError('현재 판매 단위와 단위 환산규칙 불일치')

def replace_catalog(cfg, rows, source='수동', matcher=None, stock_cfg=None):
    """Validate the complete import before comparing and replacing the last saved catalog."""
    if not cfg['categories'] or not rows:
        raise ValueError('불러온 옵션이 없습니다. 기존 목록을 유지합니다.')
    if {str(o['product']) for o in rows} != set(cfg['categories'].values()):
        raise ValueError('등록된 카테고리의 옵션이 누락되었습니다.')
    old=validate_config(cfg)
    stamp=datetime.now(ZoneInfo('Asia/Seoul')).isoformat(timespec='seconds')
    new=validate_config({**old,'options':rows,'catalog_updated_at':stamp})
    previous=old['catalog_snapshot']
    if matcher is not None and stock_cfg is not None:
        seed_rule_refs(new,catalog_items({'options':previous},matcher),stock_cfg,matcher)
    events=catalog_diff(previous,new['options'],matcher) if previous else []
    new['catalog_history']=(old['catalog_history']+[{'at':stamp,'source':source,'initial':not bool(previous),'events':events}])[-5:]
    new['catalog_snapshot']=catalog_snapshot(new['options'])
    return validate_config(new)


def catalog_items(cfg, matcher):
    """Build views from saved option labels; no network or stock query."""
    items=[]
    for o in cfg['options']:
        label,name,spec=option_fields(o['label'])
        display,ok,_=market_match(o['label'],matcher)
        key=('mapped',display) if ok else ('raw',name)
        items.append({**o,'name':name or label,'spec':spec,'display':display if ok else '',
                      'matched':bool(ok),'group':key})
    cats=defaultdict(set)
    for row in items: cats[row['group']].add(row['category'])
    for row in items: row['duplicate']=len(cats[row['group']])>1
    return items


def catalog_groups(items):
    groups={}
    for row in items:
        groups.setdefault(row['group'],[]).append(row)
    return groups


def resolve_stock_base(display, stock_cfg, matcher, require_rules=True):
    """The ratio key must be the existing MAP/MUL base, not a guessed alias."""
    candidates=[]
    for p in stock_cfg.get('products',[]):
        name=str(p.get('name') or '').strip()
        if not name: continue
        keyword=str(p.get('keyword') or name)
        mapped,ok,_=matcher(keyword)
        mapped_name,ok_name,_=matcher(name)
        if name==display or (ok and mapped==display) or (ok_name and mapped_name==display):
            candidates.append(name)
    candidates=list(dict.fromkeys(candidates))
    if len(candidates)!=1:
        return None, '재고 산출 기준 상품 미연결' if not candidates else '재고 산출 기준 상품 중복: '+', '.join(candidates)
    base=candidates[0]
    if require_rules and not stock_cfg.get('rules',{}).get(base):
        return None, f'{base}: MAP/MUL 규칙 미등록'
    return base, ''


# Read-only comparison of persisted rules. This does not change allocation math.
def compare_sale_units(items, stock_cfg, matcher, expression_rules):
    """Classify explicit units in either direction; expression rules suggest confirmed values only."""
    pack, box, ea = expression_rules
    result=[]
    for group in catalog_groups(items).values():
        active=[r for r in group if r.get('enabled',True)]
        if not active: continue
        name=active[0]['display'] if active[0]['matched'] else active[0]['name']
        row={'name':name,'matched':bool(active[0]['matched']), 'normal_specs':[],
             'market_specs':list(dict.fromkeys(r['spec'] for r in active)),
             'unit':'','target':'','normal_unit':'','market_unit':'','suggested':None,'base':'','status':'unknown','reason':'','hint':''}
        result.append(row)
        hints=[]
        for rules,unit,key,mult in ((pack,'팩','size_g',1),(box,'박스','size_kg',1000),(ea,'개','size_g',1)):
            if name in rules:
                try:
                    g=Decimal(str(rules[name][key]))*mult
                    if g.is_finite() and g>0: hints.append(f'1{unit} = {g.normalize():f}g')
                except (ValueError,ArithmeticError,KeyError,TypeError): pass
        row['hint']=' / '.join(hints)
        if not row['matched']:
            row['reason']='상품명 매칭 규칙 미연결'; continue
        try: market_units={spec_amount(r['label'])[0] for r in active}
        except ValueError:
            row['reason']='장보기 판매 규격 확인 필요'; continue
        base,error=resolve_stock_base(name,stock_cfg,matcher)
        if not base:
            row['reason']=error + (' — 제품별 합계 표현 규칙 참고 가능 (실제 판매 규격 확인 필요)' if hints else ''); continue
        row['base']=base
        product=next(p for p in stock_cfg['products'] if p.get('name')==base)
        base_kw=str(product.get('keyword') or base).strip()
        normal_units=set(); incomplete=False
        for rule in stock_cfg['rules'][base]:
            keyword=str(rule.get('keyword') or '').strip()
            if not keyword: incomplete=True; continue
            scoped=keyword if base_kw in keyword else f'{base_kw} {keyword}'
            try:
                unit,amount=spec_amount(scoped)
                # Retain human-readable g/kg/count from the actual keyword.
                _,_,spec=option_fields(scoped.replace(',',''))
                if spec=='확인 필요': raise ValueError('규격 없음')
                normal_units.add(unit)
                if spec not in row['normal_specs']: row['normal_specs'].append(spec)
            except ValueError: incomplete=True
        if incomplete or not normal_units:
            row['reason']='일반상품 MAP/MUL 키워드에 명확한 판매 규격이 없음'; continue
        if len(normal_units)!=1 or len(market_units)!=1:
            row['reason']='여러 판매 단위가 혼용됨 — 개별 확인 필요'; continue
        nu=next(iter(normal_units)); mu=next(iter(market_units))
        row['normal_unit']=nu; row['market_unit']=mu
        if nu==mu:
            row['status']='same'; continue
        # Prefer 1 count = X g when possible, otherwise 1 normal unit = X market units.
        u,v=(mu,'g') if nu=='g' else ((nu,'g') if mu=='g' else (nu,mu))
        row.update(status='needed',unit=u,target=v)
        if v=='g':
            rule_map,field,mult={'팩':(pack,'size_g',1),'박스':(box,'size_kg',1000),'개':(ea,'size_g',1)}.get(u,({},'',1))
            try:
                candidate=Decimal(str(rule_map[name][field]))*mult
                if candidate.is_finite() and candidate>0: row['suggested']=float(candidate)
            except (KeyError,TypeError,ValueError,ArithmeticError): pass
    return sorted(result,key=lambda r:r['name'])


def allocation_catalog_items(cfg, stock_cfg, matcher):
    """Only compare products with an explicitly saved allocation rule.
    Existing option keys identify changed aliases even when a mapping was removed.
    """
    ratios=cfg.get('ratios',{})
    if not ratios: return []
    refs=[r for base,rs in cfg.get('rule_refs',{}).get('ratios',{}).items() if base in ratios for r in rs]
    keys={option_key(r) for r in refs}
    names={r['display'] or r['name'] for r in refs}
    result=[]
    for group in catalog_groups(catalog_items(cfg,matcher)).values():
        first=group[0]; name=first['display'] or first['name']
        base,_=resolve_stock_base(name,stock_cfg,matcher,require_rules=False)
        if name in ratios or base in ratios or name in names or keys.intersection(option_key(r) for r in group):
            result.extend(group)
    return result


def cached_sale_unit_comparison(cfg, stock_cfg, mapping_rules, matcher, expression_rules):
    """Derived cache on the existing persistent disk, invalidated by input content.

    No live API, no new IDs, no writes to user rules. Read-only cache failure
    falls back to an in-process calculation.
    """
    import hashlib
    inputs={'version':3,'options':catalog_snapshot(cfg['options']),
            'ratios':sorted(cfg.get('ratios',{})), 'ratio_refs':cfg.get('rule_refs',{}).get('ratios',{}),
            'products':stock_cfg.get('products',[]),'rules':stock_cfg.get('rules',{}),
            'mapping':mapping_rules,'expressions':expression_rules}
    key=hashlib.sha256(json.dumps(inputs,ensure_ascii=False,sort_keys=True,default=str).encode('utf-8')).hexdigest()
    path=config_path().with_name('market_unit_comparison.json')
    try:
        cached=json.loads(path.read_text(encoding='utf-8'))
        if cached.get('fingerprint')==key and isinstance(cached.get('rows'),list):
            return cached['rows']
    except (OSError,ValueError,AttributeError): pass
    rows=compare_sale_units(allocation_catalog_items(cfg,stock_cfg,matcher),stock_cfg,matcher,expression_rules)
    try:
        path.parent.mkdir(parents=True,exist_ok=True)
        fd,tmp=tempfile.mkstemp(dir=path.parent,prefix='market_units_',suffix='.tmp')
        try:
            with os.fdopen(fd,'w',encoding='utf-8') as f:
                json.dump({'fingerprint':key,'rows':rows},f,ensure_ascii=False)
            os.replace(tmp,path)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
    except OSError: pass
    return rows

def load_config():
    p=config_path()
    if not p.exists(): return validate_config({})
    return validate_config(json.loads(p.read_text(encoding='utf-8')))


def save_config(data):
    data=validate_config(data); p=config_path(); p.parent.mkdir(parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(dir=p.parent, prefix='market_', suffix='.tmp')
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f: json.dump(data,f,ensure_ascii=False,indent=2)
        os.replace(name,p)
    finally:
        if os.path.exists(name): os.unlink(name)


def lines(v):
    return str(v if v is not None else '').replace('\r\n','\n').split('\n')


def excel_options(ws, header_row, cfg):
    """Read actual SmartStore multiline option columns. Fail closed on malformed data."""
    cols={str(c.value).strip():c.column for c in ws[header_row] if c.value is not None}
    needed=['상품번호','옵션명','옵션번호','옵션값','옵션 재고수량','옵션 사용여부']
    cats={v:k for k,v in cfg['categories'].items()}
    if not cats: return [], set()
    if any(k not in cols for k in needed): raise ValueError('장보기 옵션 재고 변경에는 옵션번호/옵션값/옵션 재고수량/옵션 사용여부가 포함된 스마트스토어 수정양식이 필요합니다.')
    rows=[]; excluded=set(); seen=set()
    for r in range(header_row+1,ws.max_row+1):
        p=str(ws.cell(r,cols['상품번호']).value or '').strip()
        name=ws.cell(r,cols['옵션명']).value
        if p not in cats and not is_market(name): continue
        excluded.add(r)
        if p not in cats: continue
        if not is_market(name): raise ValueError(f'등록 상품 {p}: 상품 골라담기 옵션명 확인 필요')
        if p in seen: raise ValueError(f'중복 상품 행: {p}')
        seen.add(p)
        ids,labels,stocks,enabled=[lines(ws.cell(r,cols[k]).value) for k in needed[2:]]
        if not (len(ids)==len(labels)==len(stocks)==len(enabled)) or not all(i.isdigit() for i in ids) or len(set(ids))!=len(ids): raise ValueError(f'옵션 행 길이/ID 불일치: {p}')
        for j,(i,label,q,on) in enumerate(zip(ids,labels,stocks,enabled)):
            if not re.fullmatch(r'\d+',q.strip()) or on.strip() not in ('Y','N'): raise ValueError(f'옵션 재고/사용여부 오류: {p}')
            rows.append({'product':p,'id':i,'label':label,'category':cats[p],'enabled':on.strip()=='Y','stock':int(q),'row':r,'index':j,'stock_col':cols['옵션 재고수량']})
    if seen != set(cats): raise ValueError('등록된 장보기 상품이 엑셀에 모두 포함되어야 합니다: '+', '.join(sorted(set(cats)-seen)))
    return rows,excluded


def allocate(normal, options, ratio, weight=None):
    """normal: [(key, spec, integer delta)], options: list of option dicts.
    Returns nonnegative integer increments, never exceeds original total."""
    normal_specs=[]; units=set(); total=Decimal(0); raw_normal=[]; raw_options=[]
    for key,label,qty in normal:
        q=Decimal(str(qty)); u,a=spec_amount(label)
        if not q.is_finite() or q<0 or q!=q.to_integral_value(): raise ValueError('배분 대상의 기존 재고 증감은 0 이상의 정수여야 합니다.')
        raw_normal.append((key,u,a,int(q))); units.add(u)
    for o in options:
        if not o.get('enabled',True): continue
        u,a=spec_amount(o['label']); units.add(u); raw_options.append((o,u,a))
    if not raw_options or not raw_normal: raise ValueError('장보기 연결 없음')
    if len(units)==1: target=next(iter(units))
    elif weight and units.issubset({weight['unit'],weight_target(weight)}):
        target=weight_target(weight)
    else: raise ValueError('판매 단위 불일치 (단위 환산규칙 확인)')
    for key,u,a,q in raw_normal:
        a=convert_amount(a,u,target,weight); normal_specs.append((key,a,q)); total+=a*q
    opts=[(o,convert_amount(a,u,target,weight)) for o,u,a in raw_options]
    # Duplicate categories must represent identical sale units for equal-count allocation.
    if len({a for _,a in opts}) != 1: raise ValueError('중복 장보기 옵션의 판매 규격이 다릅니다.')
    ratio=Decimal(str(ratio))/100; a=opts[0][1]
    nmarket=int((total*(1-ratio)/a).to_integral_value(rounding=ROUND_FLOOR))
    budget=total-a*nmarket
    # Keep existing proportions as far as feasible; round larger packs first, then fill residual with smallest.
    nd={}; used=Decimal(0)
    ordered=sorted(normal_specs,key=lambda x:(-x[1],str(x[0])))
    for key,size,q in ordered:
        n=min(int((Decimal(q)*ratio).to_integral_value(rounding=ROUND_HALF_UP)),int((budget-used)//size))
        nd[key]=n; used+=size*n
    if ratio>0:
        key,size,_=min(ordered,key=lambda x:(x[1],str(x[0])))
        n=int((budget-used)//size); nd[key]+=n; used+=size*n
    od={}; opts.sort(key=lambda x:(CATEGORIES.index(x[0]['category']) if x[0]['category'] in CATEGORIES else 99,x[0]['category'],x[0]['id']))
    for j,(o,_) in enumerate(opts): od[(o['product'],o['id'])]=nmarket//len(opts)+(j<nmarket%len(opts))
    return nd,od,total-used-a*nmarket


def plan_allocations(rows, actions, missing, cfg, options, match_product):
    """Build deltas for existing rules; preserve nonconfigured products, skip invalid configured groups entirely."""
    deltas={}; od={}; warnings=[]; ratios=cfg['ratios']; market_ids=set(cfg['categories'].values())
    def matching(a,name): return bool(a.get('match_tokens')) and all(t in name for t in a['match_tokens'])
    candidates=defaultdict(list); blocked=set()
    for key,name in rows:
        matched=[a for a in actions if matching(a,name)]
        if not matched: continue
        bases={b for a in matched for b in a.get('bases',[])}
        selected=bases & set(ratios)
        if selected:
            if len(bases)!=1 or len(matched)!=1:
                blocked.update(selected); continue
            b=next(iter(selected)); candidates[b].append((key,name,matched[0]['delta'],matched[0]))
        else: deltas[key]=sum(float(a['delta']) for a in matched)
    bad=set(missing['기준상품'].astype(str)) if '기준상품' in missing else set()
    for b in ratios:
        relevant=[a for a in actions if b in a.get('bases',[])]
        if b in bad or b in blocked:
            warnings.append(f'{b}: 매핑 누락 또는 중복 규칙 — 양쪽 변경 안 함'); continue
        if not relevant: continue
        group=candidates.get(b,[])
        try:
            if any(sum(1 for x in group if x[3] is a)!=1 for a in relevant): raise ValueError('일반상품 규칙별 대상이 1개씩 정확히 연결되지 않음')
            # Map option and normal names using existing display-name rules; no new aliases.
            display,ok,_=match_product(group[0][1])
            if not ok: raise ValueError('일반상품 상품명 매칭 실패')
            if any(match_product(x[1])[:2] != (display,True) for x in group): raise ValueError('일반상품 표시명 불일치')
            allocation_review(cfg,b,display,options,match_product)
            linked=[o for o in options if market_match(o['label'],match_product)[:2] == (display,True) and o.get('enabled',True)]
            if ratios[b]==100 and not linked:
                for key,_,d,_ in group: deltas[key]=d
                continue
            nd,oo,remainder=allocate([(k,n,d) for k,n,d,_ in group],linked,ratios[b],cfg['weights'].get(display))
            if set(oo)&set(od): raise ValueError('동일 장보기 옵션에 여러 산출 상품이 연결됨')
            deltas.update(nd); od.update(oo)
            if remainder: warnings.append(f'{b}: 판매 규격 미만 잔량 {remainder} (판매 등록 제외)')
        except Exception as e: warnings.append(f'{b}: {e} — 양쪽 변경 안 함')
    return deltas,od,warnings


def apply_excel_option_deltas(ws, options, increments):
    groups=defaultdict(list); changes=[]
    for o in options: groups[(o['row'],o['stock_col'])].append(o)
    for (r,c), group in groups.items():
        q=lines(ws.cell(r,c).value); changed=False
        for o in group:
            delta=increments.get((o['product'],o['id']),0)
            if not delta: continue
            i=o['index']; new=o['stock']+delta; q[i]=str(new); changed=True
            changes.append({'행번호':r,'상품명':f"[천원의 장보기] {o['category']} / {o['label']}",'기존재고':o['stock'],'증감':delta,'최종재고':new,'매칭키워드':o['id'],'원천상품':'천원의 장보기'})
        if changed: ws.cell(r,c).value='\n'.join(q)
    return changes


def relay_call(path, body):
    import requests
    url=os.environ.get('RELAY_BASE_URL','').strip().rstrip('/')
    token=os.environ.get('RELAY_SHARED_TOKEN','').strip()
    if not url or not token: raise RuntimeError('기존 RELAY_BASE_URL / RELAY_SHARED_TOKEN 설정 필요')
    r=requests.post(url+path,json=body,headers={'Authorization':f'Bearer {token}'},timeout=60)
    if r.status_code==404: raise RuntimeError('맥미니 중계서버에 market_relay_addon.py의 옵션 경로를 추가해야 합니다.')
    if not r.ok: raise RuntimeError(f'장보기 중계 호출 실패: HTTP {r.status_code} (실제 반영 여부 확인 후 재시도)')
    data=r.json()
    if not isinstance(data,dict) or data.get('ok') is not True: raise RuntimeError('장보기 중계 응답 오류. 실제 재고 확인 필요')
    return data


def fetch_live_options(cfg):
    if not cfg['categories']: raise ValueError('카테고리 상품번호를 먼저 등록하세요.')
    result=relay_call('/naver/market/options/read',{'products':list(cfg['categories'].values())})
    cats={v:k for k,v in cfg['categories'].items()}; rows=[]; seen=set()
    for o in result['options']:
        p=str(o['product']); i=str(o['id'])
        if p not in cats or (p,i) in seen: raise ValueError('중계 옵션 연결 정보 불일치')
        seen.add((p,i)); rows.append({**o,'product':p,'id':i,'category':cats[p]})
    if {o['product'] for o in rows} != set(cats): raise ValueError('등록 상품의 옵션 조회 누락')
    return rows


def push_live_options(options, increments=None, absolute=None):
    changes=[]
    for o in options:
        key=(o['product'],o['id']); old=int(o['stock'])
        if absolute is not None:
            if key not in absolute: continue
            new=int(absolute[key])
        else: new=old+int((increments or {}).get(key,0))
        if new==old: continue
        if new<0: raise ValueError('재고는 0 이상이어야 합니다.')
        changes.append({'product':o['product'],'id':o['id'],'origin':o['origin'],'label':o['label'],'expected':old,'stock':new})
    if not changes: return {'sent':0}
    return relay_call('/naver/market/options/update',{'changes':changes})
