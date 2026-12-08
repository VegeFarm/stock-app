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
SPEC = re.compile(r'(\d+(?:\.\d+)?)\s*(kg|g|통|개|팩|봉|단|박스)', re.I)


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
    if u == 'kg': return 'g', n * 1000
    if u == 'g': return 'g', n
    if weight and u == weight.get('unit'):
        return 'g', n * Decimal(str(weight['grams']))
    return u, n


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
        d=Decimal(str(v['grams']))
        if v['unit'] not in ('통','개','팩','봉','단','박스') or not d.is_finite() or d <= 0: raise ValueError('환산 단위 및 중량 확인 필요')
        ww[str(k)] = {'unit':v['unit'],'grams':float(d)}
    oo=[]; seen=set()
    for o in options:
        p=str(o['product']); i=str(o['id']); label=str(o['label']); category=str(o.get('category',''))
        if p not in cats.values() or not i.isdigit() or (p,i) in seen or not label.strip(): raise ValueError('옵션 연결 정보 오류')
        expected_category=next(k for k,v in cats.items() if v==p)
        if category and category!=expected_category: raise ValueError('옵션 카테고리 연결 정보 오류')
        seen.add((p,i)); oo.append({'product':p,'id':i,'label':label,'category':expected_category,'enabled':bool(o.get('enabled',True)), **({'origin':str(o['origin'])} if o.get('origin') else {})})
    return {'version':1,'categories':cats,'ratios':rr,'weights':ww,'options':oo,
            'catalog_updated_at':str(data.get('catalog_updated_at') or '')}


def replace_catalog(cfg, rows):
    """Validate a complete import before replacing the last saved catalog."""
    if not cfg['categories'] or not rows:
        raise ValueError('불러온 옵션이 없습니다. 기존 목록을 유지합니다.')
    if {str(o['product']) for o in rows} != set(cfg['categories'].values()):
        raise ValueError('등록된 카테고리의 옵션이 누락되었습니다.')
    new = {**cfg, 'options':rows,
           'catalog_updated_at':datetime.now(ZoneInfo('Asia/Seoul')).isoformat(timespec='seconds')}
    return validate_config(new)


def catalog_items(cfg, matcher):
    """Build views from saved option labels; no network or stock query."""
    items=[]
    for o in cfg['options']:
        label=option_text(o['label']).replace('㎏','kg')
        matches=list(SPEC.finditer(label))
        # Retain the original option if the specification is ambiguous.
        if len(matches)==1 and '~' not in label:
            m=matches[0]
            name=label[:m.start()].strip()
            spec=m.group(0).replace(' ','')
            suffix=label[m.end():].strip()
            if suffix: spec+=' '+suffix
        else:
            name=label; spec='확인 필요'
        display,ok,_=matcher(label)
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


def resolve_stock_base(display, stock_cfg, matcher):
    """The ratio key must be the existing MAP/MUL base, not a guessed alias."""
    candidates=[]
    for p in stock_cfg.get('products',[]):
        name=str(p.get('name') or '').strip()
        if not name: continue
        keyword=str(p.get('keyword') or name)
        mapped,ok,_=matcher(keyword)
        if (ok and mapped==display) or (not ok and name==display):
            candidates.append(name)
    candidates=list(dict.fromkeys(candidates))
    if len(candidates)!=1:
        return None, '재고 산출 기준 상품 미연결' if not candidates else '재고 산출 기준 상품 중복: '+', '.join(candidates)
    base=candidates[0]
    if not stock_cfg.get('rules',{}).get(base):
        return None, f'{base}: MAP/MUL 규칙 미등록'
    return base, ''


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
    normal_specs=[]; units=set(); total=Decimal(0)
    for key,label,qty in normal:
        q=Decimal(str(qty)); u,a=spec_amount(label)
        if not q.is_finite() or q<0 or q!=q.to_integral_value(): raise ValueError('배분 대상의 기존 재고 증감은 0 이상의 정수여야 합니다.')
        normal_specs.append((key,a,int(q))); units.add(u); total+=a*q
    opts=[]
    for o in options:
        if not o.get('enabled',True): continue
        u,a=spec_amount(o['label'],weight); units.add(u); opts.append((o,a))
    if len(units)!=1 or not opts or not normal_specs: raise ValueError('판매 단위 불일치/장보기 연결 없음 (중량 환산규칙 확인)')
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
            linked=[o for o in options if match_product(option_text(o['label']))[:2] == (display,True) and o.get('enabled',True)]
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
