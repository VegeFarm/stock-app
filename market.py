"""천원의 장보기: 주문 규격, 상품목록, 판매상품 관리 및 설정."""
import json
import os
import re
import tempfile
from decimal import Decimal
from pathlib import Path
from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

PREFIX = '상품 골라담기'
MARKET_LABEL = '천원의장보기'
NORMAL_LABEL = '채소팜상품'
CATEGORIES = ['샐러드·쌈채소', '생허브·시트러스', '요리채소·가니쉬']
UNITS = ('g','통','개','팩','봉','단','박스')
SPEC = re.compile(r'(\d+(?:,\d{3})*(?:\.\d+)?)\s*(kg|g|통|개|팩|봉|단|박스|(?:box|pack|ea)(?![a-z]))', re.I)


SALE_SUFFIXES = {"box": "박스", "pack": "팩", "ea": "개"}


def normalize_sale_suffix(spec):
    return re.sub(r"(?<=\d)(?:box|pack|ea)$", lambda m: SALE_SUFFIXES[m[0].lower()], spec, flags=re.I)


def is_market(value):
    return str(value or '').strip().startswith(PREFIX)


def option_text(value):
    s = str(value or '').strip()
    if is_market(s):
        s = s[len(PREFIX):].lstrip(' :：')
    return re.sub(r'^\s*\d+\s*(?:\.(?!\d)|\))\s*', '', s).strip()


def invoice_kind(value):
    return 'market' if re.sub(r'\s+', '', str(value or '')) == MARKET_LABEL else 'normal'


def spec_amount(value):
    """Return (base unit, amount). Only explicit, unambiguous sale specs accepted."""
    s = option_text(value).replace('㎏', 'kg').replace(',', '')
    matches = list(SPEC.finditer(s))
    if len(matches) != 1 or '~' in s:
        raise ValueError(f'판매 규격 확인 필요: {value}')
    n, u = matches[0].groups(); n = Decimal(n); u = u.lower()
    if n <= 0:
        raise ValueError(f'잘못된 판매 규격: {value}')
    if u == 'kg': u,n='g',n*1000
    return SALE_SUFFIXES.get(u, u), n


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
    # Ignore retired allocation/conversion fields even in old disk backups.
    cats = data.get('categories', {}); options = data.get('options', [])
    if not isinstance(cats, dict) or not isinstance(options, list): raise ValueError('설정 형식 오류')
    cats = {str(k): str(v).strip() for k,v in cats.items() if str(v).strip()}
    if any(not v.isdigit() or int(v) <= 0 for v in cats.values()) or len(set(cats.values())) != len(cats): raise ValueError('상품번호는 중복되지 않는 양의 정수여야 합니다.')
    oo=[]; seen=set()
    for o in options:
        p=str(o['product']); i=str(o['id']); label=str(o['label']); category=str(o.get('category',''))
        if p not in cats.values() or not i.isdigit() or (p,i) in seen or not label.strip(): raise ValueError('옵션 연결 정보 오류')
        expected_category=next(k for k,v in cats.items() if v==p)
        if category and category!=expected_category: raise ValueError('옵션 카테고리 연결 정보 오류')
        seen.add((p,i)); oo.append({'product':p,'id':i,'label':label,'category':expected_category,'enabled':bool(o.get('enabled',True)), **({'origin':str(o['origin'])} if o.get('origin') else {})})
    return {'version':1,'categories':cats,'options':oo,
            'catalog_updated_at':str(data.get('catalog_updated_at') or ''),
            'catalog_snapshot': validate_snapshot(data.get('catalog_snapshot', oo)),
            'catalog_history': validate_history(data.get('catalog_history', [])),
            'catalog_backups': validate_backups(data.get('catalog_backups', [])),
            **({'pricing':data['pricing']} if isinstance(data.get('pricing'),dict) else {})}


def option_fields(value):
    label=option_text(value).replace('㎏','kg')
    matches=list(SPEC.finditer(label))
    if len(matches)==1 and '~' not in label:
        m=matches[0]
        name=label[:m.start()].strip() or label
        spec=normalize_sale_suffix(re.sub(r'\s+', '', m.group(0)).replace(',',''))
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


def validate_backups(backups):
    """Keep five full prior catalog versions; old configurations migrate lazily."""
    if not isinstance(backups,list): raise ValueError('상품목록 백업 형식 오류')
    out=[]
    for b in backups[-5:]:
        cats=b['categories']; rows=b['options']
        if not isinstance(cats,dict): raise ValueError('상품목록 백업 카테고리 오류')
        if any(not str(v).isdigit() or int(v)<=0 for v in cats.values()) or len(set(cats.values()))!=len(cats):
            raise ValueError('상품목록 백업 상품번호 오류')
        clean=validate_snapshot(rows)
        for o,raw in zip(clean,rows):
            if cats.get(o['category'])!=o['product']: raise ValueError('상품목록 백업 연결 오류')
            if raw.get('origin'): o['origin']=str(raw['origin'])
        out.append({'at':str(b.get('at','')), 'categories':dict(cats), 'options':clean})
    return out


def catalog_state(cfg):
    """Fingerprint for stale previews (pricing changes do not invalidate a preview)."""
    import hashlib
    return hashlib.sha256(json.dumps([cfg['categories'],cfg['options'],cfg['catalog_updated_at'],cfg['catalog_backups']],ensure_ascii=False,sort_keys=True).encode()).hexdigest()


def preview_catalog(cfg,rows,matcher=None):
    old=validate_config(cfg)
    if not old['categories'] or not rows: raise ValueError('불러온 옵션이 없습니다. 기존 목록을 유지합니다.')
    incoming=validate_config({**old,'options':rows})['options']
    keys={option_key(o) for o in incoming}
    old_keys={option_key(o) for o in old['options']}
    omitted=[o for o in old['options'] if option_key(o) not in keys]
    missing=set(old['categories'].values())-{o['product'] for o in incoming}
    # ID is authoritative. Never silently pair an old ID with a new ID when retaining missing rows.
    kept=incoming+omitted
    return {'incoming':incoming,'omitted':omitted,'missing_categories':sorted(k for k,v in old['categories'].items() if v in missing),
            'keep_events':catalog_diff(old['options'],kept,matcher),
            'replace_events':catalog_diff(old['options'],incoming,matcher),
            'added':sum(option_key(o) not in old_keys for o in incoming),
            'state':catalog_state(old)}


def _with_catalog_backup(old):
    if not old['options'] and not old['catalog_updated_at']: return old['catalog_backups']
    return (old['catalog_backups']+[{'at':old['catalog_updated_at'] or '저장 시각 기록 없음','categories':old['categories'],'options':old['options']}])[-5:]


def _commit_catalog(old, rows, source, matcher=None):
    stamp=datetime.now(ZoneInfo('Asia/Seoul')).isoformat(timespec='microseconds')
    new=validate_config({**old,'options':rows,'catalog_updated_at':stamp})
    events=catalog_diff(old['options'],new['options'],matcher)
    new['catalog_history']=(old['catalog_history']+[{'at':stamp,'source':source,'initial':not bool(old['options']),'events':events}])[-5:]
    new['catalog_backups']=_with_catalog_backup(old)
    new['catalog_snapshot']=catalog_snapshot(new['options'])
    return validate_config(new)


def restore_catalog(cfg,index,matcher=None,expected_state=None):
    old=validate_config(cfg)
    if expected_state is not None and catalog_state(old)!=expected_state: raise ValueError('상품목록이 변경되었습니다. 다시 선택하세요.')
    if not 0<=index<len(old['catalog_backups']): raise ValueError('복원할 상품목록이 없습니다.')
    backup=old['catalog_backups'][index]
    if backup['categories']!=old['categories']: raise ValueError('카테고리 상품번호가 변경되어 이 목록은 복원할 수 없습니다.')
    return _commit_catalog(old,backup['options'],'상품목록 복원',matcher)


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


def replace_catalog(cfg, rows, source='수동', matcher=None, *, keep_missing=True, expected_state=None):
    """Default to non-destructive merge; explicit confirmed replacement may remove options."""
    old=validate_config(cfg)
    if expected_state is not None and catalog_state(old)!=expected_state:
        raise ValueError('저장된 상품목록이 변경되었습니다. 다시 불러와 주세요.')
    preview=preview_catalog(old,rows,matcher)
    if not keep_missing and preview['missing_categories']:
        raise ValueError('일부 카테고리가 누락되어 전체 교체할 수 없습니다. 기존 목록 유지로 저장하세요.')
    final=preview['incoming']+(preview['omitted'] if keep_missing else [])
    return _commit_catalog(old,final,source,matcher)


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


def excel_options(ws, header_row, cfg, *, allow_partial=False):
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
    if not allow_partial and seen != set(cats): raise ValueError('등록된 장보기 상품이 엑셀에 모두 포함되어야 합니다: '+', '.join(sorted(set(cats)-seen)))
    return rows,excluded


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
    if not r.ok:
        detail=''
        try:
            value=r.json().get('detail')
            if isinstance(value,str): detail=' / '+value[:500]
        except (ValueError,AttributeError): pass
        raise RuntimeError(f'장보기 중계 호출 실패: HTTP {r.status_code}{detail} (실제 반영 여부 확인 후 재시도)')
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
