"""Market price recommendations. No network calls and no general-product writes."""
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP
from collections import defaultdict
import re
import market

DEFAULTS={'normal':3245,'dawn':4070,'dawn_share':80,'recovery':50,'free':10000,'minimum':1000,'round':100,'pack':0}
ALIASES={'로메인 잎':'잎로메인','치커리(청)':'청치커리','다채(비타민)':'비타민','방울양배추':'미니양배추','양송이':'양송이버섯','느타리':'느타리버섯','팽이':'팽이버섯'}

def dec(v):
    d=Decimal(str(v))
    if not d.is_finite(): raise ValueError('숫자 확인 필요')
    return d

def norm(s): return re.sub(r'\s+','',str(s)).casefold()

def raw_name(label): return market.option_fields(label)[1].strip()

# Initial list from the supplied 2026-12-08 display-suspended CSV. User editable.
DEFAULT_EXCLUDED = ['9818124913','9429892232','9255488849','9166268984','6034435169','6034419302','6034393790','5883161168','5478114658','5089721533']

def excluded_ids(value):
    if isinstance(value,str): value=re.split(r'[\s,;]+',value.strip()) if value.strip() else []
    if not isinstance(value,list): raise ValueError('제외 상품번호 목록 형식 오류')
    out=[]
    for x in value:
        x=str(x).strip()
        if not re.fullmatch(r'[0-9]+',x) or int(x)<=0: raise ValueError('상품번호는 양의 정수만 입력하세요: '+x)
        if x not in out: out.append(x)
    return out


def validate(data):
    settings={**DEFAULTS,**data.get('settings',{})}
    for k in DEFAULTS:
        v=dec(settings[k])
        if v<0 or (k in ('dawn_share','recovery') and v>100) or (k in ('free','round') and v<=0): raise ValueError('가격책정 설정 범위 확인')
        if k not in ('dawn_share','recovery') and v!=int(v): raise ValueError('원 단위 설정은 정수로 입력하세요.')
        settings[k]=float(v) if k in ('dawn_share','recovery') else int(v)
    rate=shipping_rate(settings)
    if rate>=1: raise ValueError('판매가 반영 배송비율이 100% 이상입니다.')
    rules=[]; seen=set()
    for r in data.get('rules',SEED):
        x={k:r[k] for k in ('name','title','base_qty','unit','qty','method','amount')}
        x['name']=str(x['name']).strip(); x['title']=str(x['title']).strip()
        if not x['name'] or norm(x['name']) in seen: raise ValueError('상품별 규칙 이름 중복/누락')
        seen.add(norm(x['name']))
        # Backward compatibility: old specified-weight rules now use live sale units.
        if x['method']=='weight':
            x['method']='proportional'
            x['amount']=x['qty']
        if x['method'] not in ('proportional','ratio','fixed') or x['unit'] not in market.UNITS: raise ValueError('상품별 규칙 방식/단위 확인')
        for k in ('base_qty','qty','amount'):
            v=dec(x[k]);
            if v<=0: raise ValueError('기준 수량은 0보다 커야 합니다.')
            x[k]=float(v)
        ref=str(r.get('reference_product') or '').strip()
        if ref and (not re.fullmatch(r'[0-9]+',ref) or int(ref)<=0): raise ValueError('기준 일반상품번호는 양의 정수만 입력하세요.')
        if ref and x['method']=='ratio': x['reference_product']=ref
        rules.append(x)
    return {'settings':settings,'rules':rules,'excluded':excluded_ids(data.get('excluded',DEFAULT_EXCLUDED))}

def shipping_rate(s):
    share=dec(s['dawn_share'])/100
    return (dec(s['normal'])*(1-share)+dec(s['dawn'])*share)*dec(s['recovery'])/100/dec(s['free'])

def shipping_summary(s):
    """Display-only metrics; the pricing rate keeps its full precision."""
    share=dec(s['dawn_share'])/100
    average=dec(s['normal'])*(1-share)+dec(s['dawn'])*share
    rate=shipping_rate(s)
    burden=average-rate*dec(s['free'])
    full=0 if average==0 else (None if rate==0 else int((average/rate).to_integral_value(rounding=ROUND_CEILING)))
    return {'rate':(rate*100).quantize(Decimal('0.01'),rounding=ROUND_HALF_UP),
            'burden':int(burden.to_integral_value(rounding=ROUND_HALF_UP)), 'full':full}


def integer_display(v):
    return int(dec(v).to_integral_value(rounding=ROUND_HALF_UP))


def option_bounds(base):
    # Uploaded seller-center guide, combination options (not books).
    base=int(base)
    if base<=0: raise ValueError('카테고리 기본 판매가 확인 필요')
    low=base if base<2000 else (base+1)//2
    high=base*2 if base<10000 else base*3//2
    return low,high

def find_rule(rules,label,matcher):
    raw=raw_name(label); display,ok,_=market.market_match(label,matcher)
    exact=[r for r in rules if norm(raw) in (norm(r['name']),norm(ALIASES.get(r['name'],r['name'])))]
    if len(exact)==1: return exact[0]
    if len(exact)>1: raise ValueError('가격책정 기준 상품 중복')
    if ok:
        candidates=[]
        for r in rules:
            a,matched,_=market.market_match(r['title'] or r['name'],matcher)
            if (matched and a==display) or norm(r['name'])==norm(display): candidates.append(r)
        if len(candidates)==1: return candidates[0]
        if len(candidates)>1: raise ValueError('가격책정 기준 상품 중복')
    return None

def rule_catalog_rows(items,rules,matcher):
    """Associate current catalog options using the same rule matching as pricing."""
    out=defaultdict(list)
    for item in items:
        try:
            rule=find_rule(rules,item['label'],matcher)
        except ValueError:
            # Ambiguous rule mapping must never activate an exception.
            continue
        if rule: out[rule['name']].append(item)
    return out


def catalog_spec(items):
    """Do not guess a single specification for conflicting or missing options."""
    if not items: raise ValueError('상품목록에 없음 — 예외 규칙 비활성')
    specs={market.spec_amount(item['label']) for item in items}
    if len(specs)!=1: raise ValueError('상품목록 내 판매 규격이 서로 다릅니다.')
    unit,qty=next(iter(specs))
    if qty!=int(qty): raise ValueError('상품목록 규격이 정수가 아닙니다. 판매 규격을 확인하세요.')
    return unit,qty


def check_rule_spec(rule, unit, qty, catalog_rows=None):
    """Saved qty/unit are the last confirmed spec, not editable catalog data."""
    if catalog_rows is not None:
        current=catalog_spec(catalog_rows.get(rule['name'],[]))
        if current!=(unit,qty): raise ValueError('수정양식과 상품목록 판매 규격 불일치 — 상품목록을 최신 상태로 업데이트하세요.')
    if (unit,qty)!=(rule['unit'],dec(rule['qty'])):
        raise ValueError('장보기 판매 규격 변경 — 가격책정 예외 설정을 확인하고 다시 저장하세요.')


def reset_exception(rule):
    """Remove pricing override, not the product mapping or saved catalog metadata."""
    item={**rule,'method':'proportional','amount':rule['qty']}
    item.pop('reference_product',None)
    return item


def edit_exception_rules(rules, original, edited, catalog_rows, labels, *, action='save'):
    """Apply the chosen action only to selected rows; save also accepts the live spec."""
    if action not in ('save','delete'):
        raise ValueError('예외 규칙 작업 확인 필요')
    before={r['상품명']:r for r in original}
    after={r['상품명']:r for r in edited}
    if len(before)!=len(original) or len(after)!=len(edited) or set(before)!=set(after):
        raise ValueError('예외 규칙 표의 상품 목록이 변경되었습니다. 다시 불러오세요.')
    selected={name for name,row in after.items() if bool(row.get('선택',False))}
    if not selected:
        raise ValueError(('저장할' if action=='save' else '삭제할')+' 예외 규칙에 체크하세요.')
    if not selected.issubset({r['name'] for r in rules if r['method']!='proportional'}):
        raise ValueError('예외 규칙 목록이 변경되었습니다. 다시 불러오세요.')
    reverse={v:k for k,v in labels.items()}
    updated=[]
    for rule in rules:
        name=rule['name']
        if name not in selected:
            updated.append(rule); continue
        # Delete ignores unsaved edits and works even for missing catalog options.
        if action=='delete':
            updated.append(reset_exception(rule)); continue
        new=after[name]
        method=reverse.get(new['방식'])
        if method is None: raise ValueError(name+': 가격책정 방식 확인 필요')
        if method=='proportional':
            updated.append(reset_exception(rule)); continue
        item={**rule,'method':method}
        item.pop('reference_product',None)
        try: u,q=catalog_spec(catalog_rows.get(name,[]))
        except ValueError as e: raise ValueError(name+': '+str(e))
        amount=dec(new['설정값'])
        if amount<=0 or (method=='fixed' and amount!=int(amount)):
            raise ValueError(name+': 예외 설정값 확인 필요')
        ref=str(new.get('기준 일반상품번호') or '').strip() if method=='ratio' else ''
        if ref:
            if not re.fullmatch(r'[0-9]+',ref) or int(ref)<=0: raise ValueError(name+': 기준 일반상품번호 확인 필요')
            item['reference_product']=ref
        item.update(unit=u,qty=float(q),amount=float(amount))
        updated.append(item)
    return updated


def read_prices(ws,header,cfg):
    cols={str(c.value).strip():c.column for c in ws[header] if c.value is not None}
    for k in ('상품번호','상품명','판매가','옵션명'):
        if k not in cols: raise ValueError('수정양식에 '+k+' 열이 필요합니다.')
    normal=[]; parents={}; cats=set(cfg['categories'].values()); seen=set()
    for row in range(header+1,ws.max_row+1):
        p=str(ws.cell(row,cols['상품번호']).value or '').strip()
        if not p.isdigit(): continue
        if p in seen: raise ValueError('수정양식 상품번호 중복: '+p)
        seen.add(p)
        title=str(ws.cell(row,cols['상품명']).value or '').strip()
        price=ws.cell(row,cols['판매가']).value
        if p in cats:
            parents[p]=int(dec(price)); continue
        if market.is_market(ws.cell(row,cols['옵션명']).value): continue
        option_name=str(ws.cell(row,cols['옵션명']).value or '').strip()
        issue=''
        if option_name not in ('','배송방법'): issue='일반상품 옵션별 판매 규격 확인 필요'
        elif option_name=='배송방법' and '옵션가' in cols:
            extras=re.split(r'[,\n]',str(ws.cell(row,cols['옵션가']).value or '0'))
            try:
                if any(dec(x.strip() or 0)!=0 for x in extras): issue='배송방법별 추가금액 확인 필요'
            except (ValueError,ArithmeticError): issue='배송방법별 추가금액 확인 필요'
        try:
            d=dec(price)
            if d<=0 or d!=int(d): raise ValueError()
            price=int(d)
        except (ValueError,ArithmeticError): price=None; issue=issue or '일반상품 판매가 확인 필요'
        stock=None
        if '재고수량' in cols:
            try:
                quantity=dec(str(ws.cell(row,cols['재고수량']).value).replace(',',''))
                if quantity>=0 and quantity==int(quantity): stock=int(quantity)
            except (ValueError,ArithmeticError,TypeError): pass
        normal.append({'product':p,'title':title,'price':price,'issue':issue,'stock':stock})
    return normal,parents

# Parenthetical approximate weight is auxiliary, not an extra sale quantity.
# A range is only used to establish a lower bound; it cannot be chosen automatically.
RANGE=re.compile(r'(\d+(?:\.\d+)?)\s*(kg|g|통|개|팩|봉|단|박스)?\s*[~～–-]\s*(\d+(?:\.\d+)?)\s*(kg|g|통|개|팩|봉|단|박스)',re.I)

def sale_spec(title):
    t=str(title).replace('㎏','kg').replace(',','')
    t=re.sub(r'\([^)]*(?:약|내외)[^)]*\)','',t)
    m=RANGE.search(t)
    if m:
        n,u,n2,u2=m.groups(); u=(u or u2).lower(); u2=u2.lower()
        n,n2=dec(n),dec(n2)
        if u=='kg': u,n='g',n*1000
        if u2=='kg': u2,n2='g',n2*1000
        if u!=u2 or not 0<n<=n2 or market.SPEC.search(t[:m.start()]+t[m.end():]): raise ValueError('일반상품 범위 규격 확인 필요')
        return u,n,True
    u,n=market.spec_amount(t)
    return u,n,False

def legacy_weight(rule,record):
    # The old price workbook explicitly used 500g for the exact 1-pack mushroom SKU.
    if rule and rule['name']=='양송이' and rule['unit']=='g' and rule['base_qty']==500 and record['title']==rule['title'] and re.search(r'1\s*팩\s*\(약\s*500\s*g\)',record['title'],re.I):
        return {'unit':'팩','grams':500}
    return None

def conversion_factors(display, expression, sale, errors=()):
    """Use the exact same mapped product name and gram factors as inventory."""
    # A malformed unnamed line cannot be safely attributed to just one product.
    relevant=[e for e in errors if e.startswith('규칙 ') or e.startswith(display+':') or e.startswith(display+' ')]
    if relevant: raise ValueError('판매 단위 환산 규칙 확인: '+ '; '.join(relevant))
    expr=(expression or {}).get(display,{})
    sales=(sale or {}).get(display,{})
    if hasattr(sales, "ratios"):
        return sales.ratios
    if getattr(sales, "relative", False):
        return sales
    if len(expr)>1: raise ValueError('최종 재고 단위를 하나만 설정하세요: '+display)
    if any(u in sales and dec(sales[u])!=dec(v) for u,v in expr.items()): raise ValueError('판매 환산과 합계 표현 기준 중량 충돌: '+display)
    out={u:dec(v) for u,v in {**expr,**sales}.items()}
    if any(v<=0 for v in out.values()): raise ValueError('판매 단위 환산 중량 확인: '+display)
    return out


def select_reference(candidates, target, rule, factors=None, method='proportional'):
    if not candidates: raise ValueError('기준 일반상품 없음 (제외 목록 또는 상품명 매칭 확인)')
    factors=factors or {}
    explicit=rule.get('reference_product') if rule and method=='ratio' else None
    if explicit:
        candidates=[c for c in candidates if c['product']==explicit]
        if not candidates: raise ValueError('지정 기준 일반상품 없음 (상품번호·제외 목록·매칭 확인): '+explicit)
    parsed=[]
    for c in candidates:
        try: u,n,ranged=sale_spec(c['title'])
        except ValueError: raise ValueError('일반상품 판매 규격 확인 필요: '+c['title'])
        parsed.append((c,u,n,ranged))
    units={u for _,u,_,_ in parsed}
    if target is None: target=next(iter(units)) if len(units)==1 else 'g'
    choices=[]
    for c,u,n,ranged in parsed:
        if getattr(factors, "relative", False):
            if u not in factors or target not in factors:
                raise ValueError("개수와 중량은 별도의 환산 규칙이 필요합니다. "+c['title'])
            comparable=n*factors[u]/factors[target]
        elif u==target: comparable=n
        elif target=='g' and u in factors: comparable=n*factors[u]
        else:
            known=legacy_weight(rule,c)
            if known and (u,target)==('팩','g'): comparable=n*dec(known['grams'])
            else: raise ValueError('일반상품 판매 단위가 달라 자동 비교 불가 (환산 규칙 확인): '+c['title'])
        choices.append((comparable,c,u,n,ranged))
    smallest=min(v[0] for v in choices)
    same=[v for v in choices if v[0]==smallest]
    if any(v[4] or v[1]['issue'] or v[1]['price'] is None for v in same):
        bad=next(v for v in same if v[4] or v[1]['issue'] or v[1]['price'] is None)
        raise ValueError((bad[1]['issue'] or ('최소 판매 규격이 범위로 표시됨' if bad[4] else '일반상품 판매가 확인 필요'))+': '+bad[1]['title'])
    # Same quantity: highest listed selling price. Product ID breaks exact ties deterministically.
    return sorted(same,key=lambda v:(-v[1]['price'],v[1]['product']))[0]


def calculate(rows,normal,parents,pricing,matcher,catalog=None, *, expression=None, sale=None, conversion_errors=()):
    conf=validate(pricing); settings=conf['settings']; rate=shipping_rate(settings); results=[]
    catalog_rows=rule_catalog_rows(catalog,conf['rules'],matcher) if catalog is not None else None
    # Index once per calculation; stock zero is deliberately not a filter.
    excluded=set(conf['excluded']); by_name=defaultdict(list)
    for c in normal:
        if c['product'] in excluded: continue
        display,matched,_=market.market_match(c['title'],matcher)
        if matched: by_name[norm(display)].append(c)
    for o in rows:
        p=str(o['product']); base=parents.get(p); cur=base+o['price'] if base is not None else None
        display,matched,_=market.market_match(o['label'],matcher)
        row={'product':p,'id':str(o['id']),'category':o['category'],'name':display if matched else raw_name(o['label']), 'label':o['label'],'current':cur,'recommended':None,'apply':None,'status':'설정 확인 필요','reason':'','reference':'','reference_id':'','reference_spec':'','reference_price':None,'comparison':None,'base':base}
        try:
            if base is None: raise ValueError('카테고리 기본 판매가 없음')
            unit,qty=market.spec_amount(o['label']); rule=find_rule(conf['rules'],o['label'],matcher)
            method=rule['method'] if rule else 'proportional'
            row['method']=method
            if not matched and method!='fixed': raise ValueError('상품명 매칭 규칙 확인 필요')
            if rule and method!='proportional': check_rule_spec(rule,unit,qty,catalog_rows)
            amount=dec(rule['amount']) if rule else qty
            low,high=option_bounds(base)
            if method=='fixed':
                # Fixed price is intentional: no normal-product lookup, shipping surcharge or rounding.
                if amount!=int(amount) or amount<dec(settings['minimum']): raise ValueError('고정 판매가가 정수가 아니거나 최소 판매가보다 낮음')
                rec=int(amount); row['recommended']=rec
                if not low<=rec<=high: raise ValueError(f'고정 판매가가 옵션가 허용 범위({low:,}~{high:,}원)를 벗어남')
                row.update(apply=rec,status='정상',reason='고정 판매가 적용 (기준 일반상품 불필요)')
                # Fixed prices do not depend on a normal product. Find a reference
                # for inventory only; failure must never invalidate the fixed price.
                if matched:
                    try:
                        factors=conversion_factors(display,expression,sale,conversion_errors)
                        target='g' if not getattr(factors, "relative", False) and unit!='g' and unit in factors else unit
                        _,c,_,_,_=select_reference(by_name[norm(display)],target,None,factors,'proportional')
                        row['stock_reference_id']=c['product']
                    except (ValueError,ArithmeticError,TypeError,KeyError): pass
            else:
                # Automatic ratio selection uses exactly the same comparison units
                # as the proportional method. Explicit ratio selection needs no conversion.
                explicit=method=='ratio' and bool(rule and rule.get('reference_product'))
                factors={} if explicit else conversion_factors(display,expression,sale,conversion_errors)
                target=None if explicit else unit
                effective_qty=qty
                if not explicit and not getattr(factors, "relative", False) and unit!='g' and unit in factors:
                    target='g'; effective_qty=qty*factors[unit]
                n,c,base_unit,base_qty,_=select_reference(by_name[norm(display)],target,rule,factors,method)
                price=dec(c['price'])
                row.update(reference=c['title'],reference_id=c['product'],reference_spec=f'{base_qty:f}{base_unit}',reference_price=c['price'])
                if method=='ratio': equivalent=price/amount
                else: equivalent=price/n*effective_qty
                row['comparison']=float(equivalent)
                rec=(equivalent+dec(settings['pack']))/(1-rate)
                rec=max(dec(settings['minimum']), (rec/dec(settings['round'])).to_integral_value(rounding=ROUND_CEILING)*dec(settings['round']))
                rec=int(rec); row['recommended']=rec
                if rec>high:
                    if dec(high)<equivalent:
                        row.update(status='판매 제한',reason='상한선 판매가가 기준 일반상품보다 낮음')
                    else: row.update(apply=high,status='상한선 적용')
                elif rec<low: raise ValueError('옵션가 하한선 미달')
                else: row.update(apply=rec,status='정상')
        except (ValueError,ArithmeticError,TypeError,KeyError) as e: row['reason']=str(e)
        results.append(row)
    groups=defaultdict(list)
    for row in results: groups[norm(row['name'])].append(row)
    for group in groups.values():
        if len(group)<2: continue
        try: same_spec=len({market.spec_amount(r['label']) for r in group})==1
        except ValueError: same_spec=False
        # A confirmed restriction applies to every copy of the same sale spec.
        # Do not disguise a known restriction as a generic calculation error.
        if same_spec and any(r['status']=='판매 제한' for r in group):
            for r in group:
                reason=r['reason'] if r['status']=='판매 제한' else '동일 상품의 중복 카테고리 판매 제한'
                r.update(apply=None,status='판매 제한',reason=reason)
        elif not same_spec or any(r['apply'] is None for r in group) or len({r['apply'] for r in group})>1 or len({r['recommended'] for r in group})>1:
            for r in group:
                if r['status']=='판매 제한': continue
                r.update(apply=None,status='설정 확인 필요',reason='중복 카테고리 가격 또는 규격 확인 필요'+(': '+r['reason'] if r['reason'] else ''))
    return results

def export_prices(ws,header,rows,results,prices):
    """Price-only export. Preserve all option fields except R; never mutate normal products."""
    cols={str(c.value).strip():c.column for c in ws[header] if c.value is not None}
    groups=defaultdict(list); expected={(r['product'],r['id']):r for r in results}
    for r in rows: groups[r['product']].append(r)
    if set(prices)-set(expected): raise ValueError('알 수 없는 옵션')
    if set(expected)!={(r['product'],str(r['id'])) for r in rows}: raise ValueError('가격 계산 옵션과 원본 옵션 불일치')
    # Check all categories before changing any cells.
    writes={}; errors=[]
    for p,group in groups.items():
        n=group[0]['row']; base=int(dec(ws.cell(n,cols['판매가']).value)); low,high=option_bounds(base)
        values=[]; changed=False
        for r in group:
            key=(p,str(r['id'])); old=r['price']; new=prices.get(key)
            if new is None: extra=old
            else:
                d=dec(new)
                if d!=int(d) or not low<=d<=high: raise ValueError(f"{r['label']}: 옵션가 범위 초과")
                extra=int(d)-base
            changed|=extra!=old; values.append(str(extra))
        if not changed: continue
        if '0' not in values:
            errors.append(group[0]['category']+': 옵션가 0원인 상품이 최소 1개 필요합니다.'); continue
        writes[n]='\n'.join(values)
    if errors: raise ValueError('\n'.join(errors))
    if not writes: raise ValueError('가격 변경 대상이 없습니다.')
    for n,value in writes.items(): ws.cell(n,cols['옵션가']).value=value
    for n in range(ws.max_row,header,-1):
        if n not in writes: ws.delete_rows(n)
    return len(writes)

SEED = [{'name': '로메인 잎', 'title': '채소팜 잎로메인 로메인 상추 500g', 'base_qty': 500, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '통로메인', 'title': '채소팜 통로메인 로메인 상추 500g', 'base_qty': 500, 'unit': '통', 'qty': 1, 'method': 'proportional', 'amount': 1}, {'name': '치커리(청)', 'title': '채소팜 치커리 500g 청치커리', 'base_qty': 500, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '적치커리', 'title': '채소팜 적치커리 500g', 'base_qty': 500, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '쌈케일', 'title': '채소팜 케일 300g 쌈케일', 'base_qty': 300, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '적근대', 'title': '채소팜 적근대 500g', 'base_qty': 500, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '적겨자', 'title': '채소팜 적겨자 500g', 'base_qty': 500, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '다채(비타민)', 'title': '채소팜 다채 300g 비타민채소', 'base_qty': 300, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '쌈샐러리', 'title': '채소팜 쌈샐러리 300g', 'base_qty': 300, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '쌈추', 'title': '채소팜 쌈추 500g', 'base_qty': 500, 'unit': 'g', 'qty': 50, 'method': 'proportional', 'amount': 50}, {'name': '당귀잎', 'title': '채소팜 당귀잎 500g', 'base_qty': 500, 'unit': 'g', 'qty': 50, 'method': 'proportional', 'amount': 50}, {'name': '와일드루꼴라', 'title': '채소팜 와일드루꼴라 100g 베이비루꼴라', 'base_qty': 100, 'unit': 'g', 'qty': 50, 'method': 'proportional', 'amount': 50}, {'name': '루꼴라', 'title': '채소팜 루꼴라 250g 루콜라 로케트', 'base_qty': 250, 'unit': 'g', 'qty': 50, 'method': 'proportional', 'amount': 50}, {'name': '엔다이브', 'title': '채소팜 엔다이브 100g', 'base_qty': 100, 'unit': '통', 'qty': 1, 'method': 'proportional', 'amount': 1}, {'name': '청경채', 'title': '채소팜 청경채 500g', 'base_qty': 500, 'unit': 'g', 'qty': 150, 'method': 'proportional', 'amount': 150}, {'name': '시금치', 'title': '채소팜 시금치 500g', 'base_qty': 500, 'unit': 'g', 'qty': 200, 'method': 'proportional', 'amount': 200}, {'name': '라디치오', 'title': '채소팜 라디치오 1통 이탈리안치커리 (약350g)', 'base_qty': 1, 'unit': '통', 'qty': 1, 'method': 'proportional', 'amount': 1}, {'name': '알배추', 'title': '채소팜 알배추 알배기 쌈배추 1통 (약500g)', 'base_qty': 1, 'unit': '통', 'qty': 1, 'method': 'proportional', 'amount': 1}, {'name': '바질', 'title': '채소팜 생바질 스위트 바질 잎 100g', 'base_qty': 100, 'unit': 'g', 'qty': 30, 'method': 'proportional', 'amount': 30}, {'name': '딜', 'title': '채소팜 딜 100g 허브딜 dill', 'base_qty': 100, 'unit': 'g', 'qty': 30, 'method': 'proportional', 'amount': 30}, {'name': '처빌', 'title': '채소팜 처빌 100g', 'base_qty': 100, 'unit': 'g', 'qty': 30, 'method': 'proportional', 'amount': 30}, {'name': '차이브', 'title': '채소팜 차이브 100g', 'base_qty': 100, 'unit': 'g', 'qty': 30, 'method': 'proportional', 'amount': 30}, {'name': '로즈마리', 'title': '채소팜 로즈마리 허브 생잎 100g', 'base_qty': 100, 'unit': 'g', 'qty': 20, 'method': 'proportional', 'amount': 20}, {'name': '타임', 'title': '채소팜 타임 허브 생잎 100g', 'base_qty': 100, 'unit': 'g', 'qty': 20, 'method': 'proportional', 'amount': 20}, {'name': '이탈리안파슬리', 'title': '채소팜 이탈리안파슬리 100g 이태리파슬리 향나물', 'base_qty': 100, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '파세리', 'title': '채소팜 파세리 500g 생파슬리', 'base_qty': 500, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '고수', 'title': '채소팜 고수 100g 향신료 고수나물 고수풀 향채', 'base_qty': 100, 'unit': 'g', 'qty': 50, 'method': 'proportional', 'amount': 50}, {'name': '레몬', 'title': '채소팜 레몬 1개', 'base_qty': 1, 'unit': '개', 'qty': 2, 'method': 'proportional', 'amount': 2}, {'name': '오렌지', 'title': '채소팜 오렌지 1개', 'base_qty': 1, 'unit': '개', 'qty': 1, 'method': 'proportional', 'amount': 1}, {'name': '자몽', 'title': '채소팜 자몽 1개', 'base_qty': 1, 'unit': '개', 'qty': 1, 'method': 'proportional', 'amount': 1}, {'name': '브로콜리니', 'title': '채소팜 브로콜리니 200g 제주산', 'base_qty': 200, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '아스파라거스', 'title': '채소팜 생 아스파라거스 250g 호주산', 'base_qty': 250, 'unit': 'g', 'qty': 50, 'method': 'proportional', 'amount': 50}, {'name': '방울양배추', 'title': '채소팜 방울양배추 미니양배추 500g', 'base_qty': 500, 'unit': 'g', 'qty': 50, 'method': 'proportional', 'amount': 50}, {'name': '샬롯', 'title': '채소팜 샬롯 미니양파 자색양파 300g', 'base_qty': 300, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '그린빈', 'title': '채소팜 그린빈 그린빈스 생 500g', 'base_qty': 500, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '청피망', 'title': '채소팜 청피망 1봉 (약500g)', 'base_qty': 3, 'unit': '통', 'qty': 1, 'method': 'ratio', 'amount': 3}, {'name': '양송이', 'title': '채소팜 양송이 1팩 (약500g)', 'base_qty': 500, 'unit': 'g', 'qty': 50, 'method': 'proportional', 'amount': 50}, {'name': '느타리', 'title': '채소팜 느타리버섯 1팩', 'base_qty': 1, 'unit': '팩', 'qty': 1, 'method': 'proportional', 'amount': 1}, {'name': '팽이', 'title': '채소팜 팽이버섯 1봉', 'base_qty': 1, 'unit': '봉', 'qty': 2, 'method': 'proportional', 'amount': 2}, {'name': '흙당근', 'title': '채소팜 흙당근 200g', 'base_qty': 200, 'unit': '개', 'qty': 2, 'method': 'proportional', 'amount': 2}, {'name': '가지', 'title': '채소팜 가지 1개', 'base_qty': 1, 'unit': '개', 'qty': 1, 'method': 'proportional', 'amount': 1}, {'name': '백오이', 'title': '채소팜 백오이 1개', 'base_qty': 1, 'unit': '개', 'qty': 1, 'method': 'proportional', 'amount': 1}, {'name': '쥬키니', 'title': '채소팜 쥬키니호박 쥬키니 주키니 1개', 'base_qty': 1, 'unit': '개', 'qty': 1, 'method': 'proportional', 'amount': 1}]
