"""Bulk-stock allocation. All quantities are Decimal; no fractional option stock."""
from decimal import Decimal, InvalidOperation
from pathlib import Path
from math import gcd
from functools import lru_cache
from fractions import Fraction
import json, os, tempfile
import market
import market_pricing as mp


def D(v):
    x=Decimal(str(v))
    if not x.is_finite(): raise ValueError('유효한 수량이 아닙니다.')
    return x


def config_paths():
    from config import APP_DATA_DIR
    root=Path(os.environ.get('STOCKAPP_DATA_DIR') or str(Path(APP_DATA_DIR)/'stock_bulk'))
    return root/'stock_config.json', root/'stock_config.bak.json'


def read_bulk():
    errors=[]
    for p in config_paths():
        try:
            data=json.loads(p.read_text(encoding='utf-8'))
            if not isinstance(data,dict) or not isinstance(data.get('products'),list): raise ValueError('상품목록 형식 오류')
            return data
        except FileNotFoundError: pass
        except (ValueError,OSError) as e: errors.append(str(e))
    if errors: raise ValueError('재고일괄변경 설정 읽기 실패: '+ '; '.join(errors))
    return {'products':[]}


def write_bulk(data):
    p,b=config_paths(); p.parent.mkdir(parents=True,exist_ok=True)
    if p.exists():
        try:
            old=p.read_text(encoding='utf-8'); json.loads(old); b.write_text(old,encoding='utf-8')
        except (ValueError,OSError): pass
    fd,tmp=tempfile.mkstemp(dir=p.parent,prefix='allocation_',suffix='.tmp')
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f: json.dump(data,f,ensure_ascii=False,indent=2)
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)


def identity(text,matcher):
    d,ok,_=market.market_match(text,matcher)
    return mp.norm(d) if ok else ''


def groups(products,options,matcher):
    """Resolve mapped identity first; otherwise longest literal keyword. Ties fail closed."""
    out={p['name']:[] for p in products}
    for o in options:
        label,raw,_=market.option_fields(o['label']); mapped=identity(label,matcher)
        candidates=[]
        for p in products:
            name=p['name']; kw=str(p.get('keyword') or name)
            ids={identity(t,matcher) for t in (name,kw)}-{''}
            exact=mp.norm(raw) in {mp.norm(name),mp.norm(kw)}
            literal=max([len(mp.norm(t)) for t in (name,kw) if t and mp.norm(t) in mp.norm(raw)] or [0])
            score=(2 if exact else 1 if mapped and mapped in ids else 0,literal)
            if score!=(0,0): candidates.append((score,name))
        if not candidates: continue
        best=max(s for s,n in candidates); winners=[n for s,n in candidates if s==best]
        if len(winners)==1: out[winners[0]].append(o)
        else:
            # Ambiguous option cannot be allocated to either product.
            for n in winners: out[n].extend([o,o])
    return out


def binding(o): return [str(o['product']),str(o['id']),str(o['label'])]


def _binding_identity(value):
    # Only the leading display ordinal is ignored; ID, actual name, origin
    # and specification must still match. Existing saved bindings remain valid.
    if not isinstance(value,(list,tuple)) or len(value)!=3: return None
    import re
    return (str(value[0]),str(value[1]),re.sub(r'^\s*\d+\s*[.)]\s*','',str(value[2])).strip())


def binding_matches(a,b):
    identity=_binding_identity(a)
    return identity is not None and identity==_binding_identity(b)


def eligible(cfg,mc,matcher):
    g=groups(cfg['products'],mc['options'],matcher)
    return {n:os[0] for n,os in g.items() if len(os)==1}


def sync(cfg,mc,matcher):
    """Disable rules when a previously linked option becomes absent/duplicated/changed."""
    links=eligible(cfg,mc,matcher); changed=False
    for p in cfg['products']:
        r=p.get('allocation'); o=links.get(p['name'])
        if isinstance(r,dict) and r.get('enabled') and (not o or not binding_matches(r.get('binding'),binding(o))):
            r['enabled']=False; changed=True
    return changed


def context(a):
    if not a: raise ValueError('장보기 상품명/판매단위 규칙 연결 필요')
    matcher=a['build_mapping_matcher'](a['load_mapping_rules']())
    expression,sale,errors=a['read_total_unit_rules'](a['load_rules_text']())
    return matcher,expression,sale,errors


def factors(p,o,ctx):
    matcher,expression,sale,errors=ctx
    label=o['label']; display,ok,_=market.market_match(label,matcher)
    names=[display] if ok else []
    names += [p['name'],str(p.get('keyword') or p['name'])]
    chosen=next((n for n in names if n in expression or n in sale),names[0])
    return mp.conversion_factors(chosen,expression,sale,errors)


def specs(text):
    u,q,ranged=mp.sale_spec(text)
    if ranged: raise ValueError('범위 판매규격은 자동배분 불가: '+text)
    return u,D(q)


def common_sizes(texts,fs):
    pairs=[specs(t) for t in texts]
    if getattr(fs, "relative", False):
        if any(u not in fs for u,q in pairs):
            raise ValueError("개수와 중량은 별도의 환산 규칙이 필요합니다.")
        if len({u for u,q in pairs}) > 1:
            return fs.basis, [q*fs[u] for u,q in pairs]
    if len({u for u,q in pairs})==1: return pairs[0][0],[q for u,q in pairs]
    out=[]
    for u,q in pairs:
        if u=='g': out.append(q)
        elif u in fs: out.append(q*fs[u])
        else: raise ValueError(f'판매 단위 환산 규칙 필요: {u}')
    return 'g',out


class Unrepresentable(ValueError):
    """A non-negative remainder cannot be packed in the registered normal SKUs."""


_REMAINDER_ERROR = '남은 물량을 일반상품 판매규격의 정수 수량으로 환산할 수 없습니다.'


def _integer_scale(values):
    """Convert finite Decimal quantities to exact integers on a common scale."""
    fractions=[Fraction(D(v)) for v in values]
    scale=1
    for f in fractions:
        scale=scale*f.denominator//gcd(scale,f.denominator)
    return [f.numerator*(scale//f.denominator) for f in fractions]


def _pack_exact(amount,sizes,preferred=None):
    """Exact unbounded packing using all registered SKU sizes; largest first.

    A gcd/congruence filter skips counts that cannot possibly fit the smaller
    sizes. Equal-sized SKUs are represented once, preferring existing lots.
    """
    if amount<0: return None
    target,*weights=_integer_scale([amount]+list(sizes))
    if not weights or any(w<=0 for w in weights): raise ValueError('일반상품 판매규격 확인 필요')
    preferred=preferred if preferred is not None else [0]*len(weights)
    order=sorted(range(len(weights)),key=lambda i:(-weights[i],-preferred[i],i))
    unique=[]; seen=set()
    for i in order:
        if weights[i] not in seen:
            unique.append(i); seen.add(weights[i])
    w=[weights[i] for i in unique]
    suffix=[0]*(len(w)+1)
    for i in range(len(w)-1,-1,-1): suffix[i]=gcd(w[i],suffix[i+1])

    @lru_cache(maxsize=None)
    def solve(i,remaining):
        if remaining==0: return (0,)*(len(w)-i)
        if i==len(w) or remaining<0 or remaining%suffix[i]: return None
        size=w[i]
        if i==len(w)-1:
            return (remaining//size,) if remaining%size==0 else None
        smaller_gcd=suffix[i+1]
        divisor=gcd(size,smaller_gcd)
        if remaining%divisor: return None
        step=smaller_gcd//divisor
        residue=0 if step==1 else ((remaining//divisor)*pow(size//divisor,-1,step))%step
        maximum=remaining//size
        maximum-= (maximum-residue)%step
        for count in range(maximum,-1,-step):
            tail=solve(i+1,remaining-count*size)
            if tail is not None: return (count,)+tail
        return None

    counts=solve(0,target)
    if counts is None: return None
    # Keep existing lots of the same size on their original SKU whenever possible.
    result=[D(0)]*len(weights)
    for i,count in zip(unique,counts):
        left=count
        for j in order:
            if weights[j]!=weights[i]: continue
            keep=min(left,int(preferred[j])); result[j]=D(keep); left-=keep
        result[i]+=D(left)
    return result


def redistribute(qtys,sizes,amount):
    """Prefer original small-lot deduction; exact repack only if needed."""
    amount=D(amount); sizes=[D(s) for s in sizes]; qtys=[D(q) for q in qtys]
    if amount<0: raise ValueError('음수 배분 불가')
    if not sizes or len(qtys)!=len(sizes) or any(s<=0 for s in sizes):
        raise ValueError('일반상품 판매규격 확인 필요')
    new=qtys.copy()
    if any(q<0 or q!=int(q) for q in new): raise ValueError('일반상품 증가량이 음수 또는 소수입니다.')
    total=sum(q*s for q,s in zip(qtys,sizes))
    if amount>total: raise ValueError('배분 가능 물량 부족')
    order=sorted(range(len(sizes)),key=lambda i:(sizes[i],i))
    left=amount
    for i in order:
        if left<=0: break
        size=sizes[i]; take=min(int(new[i]),int((left/size).to_integral_value(rounding='ROUND_CEILING')))
        new[i]-=take; left-=take*size
    if left>0: raise ValueError('배분 가능 물량 부족')
    spare=-left
    # Preserve the old result for every case where the existing greedy pack fits.
    greedy=new.copy(); rest=spare
    for i in reversed(order):
        n=int(rest//sizes[i]); greedy[i]+=n; rest-=n*sizes[i]
    if not rest:
        new=greedy
    else:
        packed=_pack_exact(spare,sizes)
        if packed is not None:
            new=[q+n for q,n in zip(new,packed)]
        else:
            # Some non-nested denominations require regrouping the other *new*
            # lots too. Existing sale stock is never changed by this repack.
            new=_pack_exact(total-amount,sizes,qtys)
            if new is None: raise Unrepresentable(_REMAINDER_ERROR)
    if any(q<0 or q!=int(q) for q in new) or total-sum(q*s for q,s in zip(new,sizes))!=amount:
        raise ValueError('재고 보존 검증 실패')
    return new


def downward_allocation(qtys,sizes,unit,maximum):
    """Find the largest feasible option increment <= ratio/cap limit."""
    unit=D(unit); sizes=[D(s) for s in sizes]; qtys=[D(q) for q in qtys]
    limit=D(maximum)
    if unit<=0 or not sizes or any(s<=0 for s in sizes) or len(qtys)!=len(sizes):
        raise ValueError('판매규격 확인 필요')
    if any(q<0 or q!=int(q) for q in qtys) or limit<0 or limit!=int(limit):
        raise ValueError('일반상품 증가량/장보기 배분량 정수 확인 필요')
    # A remainder must be a multiple of the gcd of all normal sizes. Skip
    # mathematically impossible increments; never round up or exceed the cap.
    *weights,option_weight=_integer_scale(sizes+[unit])
    g=0
    for w in weights: g=gcd(g,w)
    step=g//gcd(g,option_weight)
    n=int(limit)-int(limit)%step
    while n>0:
        try:
            return n,redistribute(qtys,sizes,D(n)*unit)
        except Unrepresentable:
            n-=step
    return 0,qtys.copy()


def minimum_stock(value,cap):
    """None means always replenish; zero means replenish only at zero stock."""
    if value is None: return None
    try:
        minimum=D(value)
    except (ValueError,InvalidOperation,TypeError):
        raise ValueError('최소재고는 빈칸 또는 0 이상의 정수로 입력하세요.') from None
    if minimum<0 or minimum!=int(minimum) or minimum>cap:
        raise ValueError('최소재고는 0 이상 최대재고 이하의 정수로 입력하세요.')
    return int(minimum)


def plan(cfg,mc,options,changes,inputs,ctx,missing=()):
    """Change only new normal-stock deltas. Returns copied rows, option increments and notices."""
    changes=[dict(r) for r in changes]; increments={}; notes=[]
    matcher=ctx[0]; saved=eligible(cfg,mc,matcher); live=groups(cfg['products'],options,matcher)
    for p in cfg['products']:
        name=p['name']; r=p.get('allocation') or {}
        if not r.get('enabled') or not inputs.get(name): continue
        try:
            o=saved.get(name); matches=live.get(name,[])
            if not o or len(matches)!=1 or not binding_matches(binding(o),binding(matches[0])) or not binding_matches(r.get('binding'),binding(o)): raise ValueError('장보기 옵션 미매칭/중복/변경 — 규칙 재확인')
            o=matches[0]
            if not o.get('enabled'): raise ValueError('장보기 옵션 사용 OFF')
            rate=D(r['rate']); cap=D(r['cap']); stock=D(o['stock'])
            if not 0<=rate<=100 or cap<0 or cap!=int(cap) or stock<0 or stock!=int(stock): raise ValueError('배분 비율/최대 재고/현재 재고 오류')
            minimum=minimum_stock(r.get('min_stock'),cap)
            if stock>=cap or rate==0:
                notes.append(f'{name}: 배분 없음 (최대 재고 또는 0%)'); continue
            if minimum is not None and stock>minimum:
                notes.append(f'{name}: 배분 없음 (현재 {int(stock)}개 > 최소재고 {minimum}개, 일반상품 전체 반영)'); continue
            if D(inputs[name])<=0: continue
            if name in missing: raise ValueError('MAP 미등록 입력값 또는 일반상품 규칙 매칭 누락/중복')
            # Existing matches may include multiple source bases. Never alter those ambiguously.
            rows=[i for i,c in enumerate(changes) if name in c.get('원천상품','').split(', ')]
            if not rows: raise ValueError('일반상품 규칙 매칭 없음')
            if any(changes[i]['원천상품']!=name for i in rows): raise ValueError('일반상품 중복 매칭')
            qtys=[D(changes[i]['증감']) for i in rows]
            if any(q<0 or q!=int(q) for q in qtys): raise ValueError('일반상품 증가량 정수 확인 필요')
            # Include matched zero-delta rows for repacking into a registered small SKU.
            _,sizes=common_sizes([changes[i]['상품명'] for i in rows]+[o['label']],factors(p,o,ctx))
            unit=sizes.pop(); total=sum(q*s for q,s in zip(qtys,sizes))
            n=min(int(total*rate/100//unit),int(cap-stock))
            if n<=0:
                notes.append(f'{name}: 배분 없음 (1개 미만)'); continue
            requested=n
            n,after=downward_allocation(qtys,sizes,unit,requested)
            if n<=0:
                notes.append(f'{name}: 배분 없음 (정수 환산 가능한 수량 없음, 일반상품 전체 반영)'); continue
            key=market.option_key(o)
            if key in increments: raise ValueError('장보기 옵션 중복 연결')
            for i,q in zip(rows,after):
                changes[i]['증감']=int(q); changes[i]['최종재고']=float(D(changes[i]['기존재고'])+q)
            increments[key]=n
            sale_unit,sale_qty=specs(o['label'])
            suffix=sale_unit if sale_unit!='g' and sale_qty==1 else '개'
            adjusted=f' · 판매규격 맞춤 하향 조정 {requested} → {n}개' if n<requested else ''
            notes.append(f'{name}: +{n}{suffix} ({int(stock)} → {int(stock)+n}){adjusted}')
        except (ValueError,KeyError,InvalidOperation,TypeError) as e:
            notes.append(f'⚠ {name}: 배분 제외 — {e}')
    return [r for r in changes if D(r['증감'])!=0],increments,notes


def combined_display(cfg,normal,options,ctx,normal_rows=None):
    """Preserve existing normal display unit; add market quantity in that unit where possible."""
    import re
    out=dict(normal); g=groups(cfg['products'],options,ctx[0]); warnings=[]
    for p in cfg['products']:
        name=p['name']; opts=g.get(name,[])
        if not opts: continue
        try:
            keys=[market.option_key(o) for o in opts]
            if len(keys)!=len(set(keys)): raise ValueError('옵션 연결 모호')
            opts=[o for o in opts if int(o['stock'])>0]
            if not opts: continue
            raw=out.get(name,'0'); m=re.fullmatch(r'(\d+(?:\.\d+)?)(.*)',raw)
            if not m: raise ValueError('일반 재고 단위 확인 필요')
            q=D(m[1]); u=m[2]; fs=factors(p,opts[0],ctx)
            u = market.SALE_SUFFIXES.get(u.lower(), u)
            pairs=[specs(o['label']) for o in opts]
            def check_units(units):
                if getattr(fs, "relative", False) and any(v and v not in fs for v in units):
                    raise ValueError("개수와 중량은 별도의 환산 규칙이 필요합니다.")
            check_units([u] + [v for v, n in pairs])
            if normal_rows is not None:
                # Follow the original bulk rule scopes, but use a common unit for mixed normal SKUs.
                kw=str(p.get('keyword') or name)
                rules=cfg.get('rules',{}).get(name,[])
                normal_specs=[]
                for row in normal_rows:
                    title=str(row.get('name',''))
                    matches=[(len(str(x.get('keyword',''))),x.get('keyword','')) for x in rules if x.get('keyword') and ((kw in x['keyword'] and x['keyword'] in title) or (kw in title and x['keyword'] in title))]
                    owners=[str(v.get('keyword') or v['name']) for v in cfg['products'] if str(v.get('keyword') or v['name']) in title]
                    if kw not in title or (owners and len(kw)<max(map(len,owners))) or (rules and not matches): continue
                    stock=D(row['stockQuantity'])
                    if stock==0: continue
                    try: v,n=specs(title)
                    except ValueError:
                        if not matches: raise
                        v,n=specs(max(matches)[1])
                    normal_specs.append((v,n,stock))
                if normal_specs:
                    check_units([v for v, n, stock in normal_specs])
                    u=u or normal_specs[0][0]
                    def grams(v):
                        if getattr(fs, 'relative', False): return fs[v]
                        if v=='g': return D(1)
                        if v=='kg': return D(1000)
                        if v not in fs: raise ValueError(f'{v} 판매 단위 환산 규칙 필요')
                        return fs[v]
                    q=sum((n*stock*(D(1) if v==u else grams(v)/grams(u)) for v,n,stock in normal_specs),D(0))
                elif q!=0: raise ValueError('일반 재고 매칭 확인 필요')
            if not u and q==0: u='kg' if pairs[0][0]=='g' else pairs[0][0]
            if not u: raise ValueError('일반 재고 단위 확인 필요')
            def gram(unit):
                if getattr(fs, 'relative', False): return fs[unit]
                if unit=='kg': return D(1000)
                if unit=='g': return D(1)
                if unit not in fs: raise ValueError(f'{unit} 판매 단위 환산 규칙 필요')
                return fs[unit]
            for o,(v,n) in zip(opts,pairs):
                q+=D(o['stock'])*n*(D(1) if u==v else gram(v)/gram(u))
            s=format(q.quantize(D('0.001')),'f').rstrip('0').rstrip('.')
            out[name]=(s or '0')+u
        except (ValueError,KeyError,InvalidOperation,TypeError) as e:
            out[name]=out.get(name,'0')+' (장보기 합산 확인 필요)'; warnings.append(f'{name}: {e}')
    return out,warnings


def apply_rule_edits(latest,current,edited,names):
    """Validate edited values and use the hidden product identity, never the row number."""
    if list(edited.index)!=list(names) or set(names)!=set(current):
        raise ValueError('상품목록/설정이 변경되었습니다. 다시 확인하세요.')
    import pandas as pd
    changes={}
    for n in names:
        row=edited.loc[n]
        if row['장보기 옵션']!=current[n]['label']:
            raise ValueError('장보기 옵션 연결이 변경되었습니다. 다시 확인하세요.')
        rate=D(row['배분비율']); cap=D(row['최대재고'])
        if not 0<=rate<=100 or not 0<=cap<=99999999 or cap!=int(cap):
            raise ValueError('배분 설정값 확인 필요')
        value=row['최소재고']
        try:
            minimum=minimum_stock(None if pd.isna(value) or value=='' else value,cap)
        except ValueError as e:
            raise ValueError(f'{n}: {e}') from None
        changes[n]={'enabled':bool(row['사용']),'rate':float(rate),'min_stock':minimum,'cap':int(cap),'binding':binding(current[n])}
    for p in latest['products']:
        if p['name'] in changes: p['allocation']=changes[p['name']]


def render(cfg,a):
    import streamlit as st
    import pandas as pd
    from hashlib import sha256
    from stock import _bulk_ordered_names
    bulk=read_bulk(); matcher=context(a)[0]; links=eligible(bulk,cfg,matcher)
    st.caption('재고일괄변경 상품목록·순서 자동 연동 · 중복/미등록 장보기 상품 제외 · 최소·최대재고는 장보기 옵션 개수 기준 · 배분비율은 숫자만 입력하세요.')
    st.caption('최소재고 빈칸: 기존처럼 항상 보충 · 0: 품절 시만 보충 · 숫자: 현재 재고가 해당 수량 이하일 때만 보충 (배분비율·최대재고 유지)')
    names=[n for n in _bulk_ordered_names(bulk) if n in links]
    products={p['name']:p for p in bulk['products']}
    rows=[]
    for n in names:
        r=products[n].get('allocation') or {}; o=links[n]
        rows.append({'장보기 옵션':o['label'],'배분비율':float(r.get('rate',20)),'최소재고':r.get('min_stock'),'최대재고':int(r.get('cap',20)),'사용':bool(r.get('enabled') and binding_matches(r.get('binding'),binding(o)))})
    if not rows: st.info('자동배분 가능한 상품이 없습니다. 재고일괄변경 및 장보기 상품목록을 먼저 저장하세요.'); return
    # Keep product identity in the hidden index; reset the widget if order/binding changes.
    frame=pd.DataFrame(rows,index=pd.Index(names,name='상품명'))
    frame['최소재고']=frame['최소재고'].astype('Int64')
    signature=sha256(json.dumps([names,rows,[binding(links[n]) for n in names]],ensure_ascii=False).encode()).hexdigest()[:20]
    draft = st.session_state.get('_allocation_draft')
    if draft and draft['signature'] != signature:
        st.session_state.pop('_allocation_draft', None)
        st.warning('상품목록 또는 설정이 변경되어 저장하지 않은 일괄 변경을 취소했습니다.')
        draft = None
    revision = draft['revision'] if draft else 0
    if draft:
        frame = draft['frame'].copy()
    with st.form('market_allocation_form_'+signature, enter_to_submit=False):
        entry, action = st.columns([1, 2], vertical_alignment='bottom')
        rate = entry.number_input('장보기 배분비율 (%)', min_value=0, max_value=100,
                                  value=20, step=1, key='allocation_bulk_rate')
        with action:
            apply_all = st.form_submit_button('전체 상품에 적용', use_container_width=True)
        st.caption('미사용 상품을 포함한 표 전체의 배분비율만 변경합니다. 개별 수정 후 저장하세요. 메뉴 이동 시 미저장 변경은 취소됩니다.')
        if draft:
            st.success(f"전체 {len(names)}개 상품에 {draft['rate']}% 일괄 적용 · 저장 전")
        edited=st.data_editor(frame,hide_index=True,num_rows='fixed',use_container_width=True,disabled=['장보기 옵션','_index'],column_config={'배분비율':st.column_config.NumberColumn('배분비율',min_value=0,max_value=100,step=1,format='%g%%',required=True),'최소재고':st.column_config.NumberColumn('최소재고',min_value=0,max_value=99999999,step=1,format='%d',required=False,help='빈칸: 항상 보충 / 0: 품절 시만 / 숫자: 해당 수량 이하일 때 보충'),'최대재고':st.column_config.NumberColumn('최대재고',min_value=0,max_value=99999999,step=1,format='%d',required=True),'사용':st.column_config.CheckboxColumn('사용',required=True)},key=f'market_allocation_editor_{signature}_{revision}')
        save=st.form_submit_button('💾 자동배분 규칙 저장',use_container_width=True,type='primary')
    if apply_all:
        if not 0 <= rate <= 100:
            st.error('배분비율은 0~100 사이로 입력하세요.')
            return
        staged = edited.copy()
        staged['배분비율'] = float(rate)
        st.session_state['_allocation_draft'] = {
            'signature': signature, 'revision': revision + 1, 'rate': rate, 'frame': staged,
        }
        st.rerun()
    if save:
        latest=read_bulk(); mc=market.load_config(); current=eligible(latest,mc,matcher)
        if latest!=bulk or {n:binding(o) for n,o in current.items()}!={n:binding(o) for n,o in links.items()}: raise ValueError('상품목록/설정이 변경되었습니다. 다시 확인하세요.')
        apply_rule_edits(latest,current,edited,names)
        write_bulk(latest)
        st.session_state.pop('_allocation_draft', None)
        st.success('자동배분 규칙 저장 완료')
        st.rerun()
