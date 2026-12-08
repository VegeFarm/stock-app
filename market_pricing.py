"""Market price recommendations. No network calls and no general-product writes."""
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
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
        if not x['name'] or not x['title'] or norm(x['name']) in seen: raise ValueError('상품별 규칙 이름 또는 기준 상품명 중복/누락')
        seen.add(norm(x['name']))
        if x['method'] not in ('proportional','weight','ratio','fixed') or x['unit'] not in market.UNITS: raise ValueError('상품별 규칙 방식/단위 확인')
        for k in ('base_qty','qty','amount'):
            v=dec(x[k]);
            if v<=0: raise ValueError('기준 수량은 0보다 커야 합니다.')
            x[k]=float(v)
        rules.append(x)
    return {'settings':settings,'rules':rules}

def shipping_rate(s):
    share=dec(s['dawn_share'])/100
    return (dec(s['normal'])*(1-share)+dec(s['dawn'])*share)*dec(s['recovery'])/100/dec(s['free'])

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
            a,matched,_=market.market_match(r['title'],matcher)
            if matched and a==display: candidates.append(r)
        if len(candidates)==1: return candidates[0]
        if len(candidates)>1: raise ValueError('가격책정 기준 상품 중복')
    return None

def read_prices(ws,header,cfg):
    cols={str(c.value).strip():c.column for c in ws[header] if c.value is not None}
    for k in ('상품번호','상품명','판매가','옵션명'):
        if k not in cols: raise ValueError('수정양식에 '+k+' 열이 필요합니다.')
    normal=defaultdict(list); parents={}; cats=set(cfg['categories'].values())
    for row in range(header+1,ws.max_row+1):
        p=str(ws.cell(row,cols['상품번호']).value or '').strip()
        if not p.isdigit(): continue
        title=str(ws.cell(row,cols['상품명']).value or '').strip()
        price=ws.cell(row,cols['판매가']).value
        if p in cats:
            if p in parents: raise ValueError('카테고리 상품 행 중복')
            parents[p]=int(dec(price)); continue
        if market.is_market(ws.cell(row,cols['옵션명']).value): continue
        # A normal combination-option base price is not a proven SKU price.
        option_name=str(ws.cell(row,cols['옵션명']).value or '').strip()
        if option_name not in ('','배송방법'): continue
        if option_name=='배송방법' and '옵션가' in cols:
            extras=re.split(r'[,\n]',str(ws.cell(row,cols['옵션가']).value or '0'))
            try:
                if any(dec(x.strip() or 0)!=0 for x in extras): continue
            except (ValueError,ArithmeticError): continue
        try:
            d=dec(price)
            if d<=0 or d!=int(d): continue
        except (ValueError,ArithmeticError): continue
        normal[title].append(int(d))
    return normal,parents

def calculate(rows,normal,parents,pricing,matcher):
    conf=validate(pricing); settings=conf['settings']; rate=shipping_rate(settings); results=[]
    for o in rows:
        p=str(o['product']); base=parents.get(p); cur=base+o['price'] if base is not None else None
        display,matched,_=market.market_match(o['label'],matcher)
        row={'product':p,'id':str(o['id']),'category':o['category'],'name':display if matched else raw_name(o['label']), 'label':o['label'],'current':cur,'recommended':None,'apply':None,'status':'확인 필요','reason':'','reference':'','comparison':None,'base':base}
        try:
            if base is None: raise ValueError('카테고리 기본 판매가 없음')
            unit,qty=market.spec_amount(o['label']); rule=find_rule(conf['rules'],o['label'],matcher)
            if rule is None:
                # New item: only use a uniquely matched smallest SKU with a clear matching unit.
                if not matched: raise ValueError('상품별 가격책정 기준 미등록')
                candidates=[]
                for title,prices in normal.items():
                    a,ok,_=market.market_match(title,matcher)
                    if not ok or a!=display or len(prices)!=1: continue
                    try: u,n=market.spec_amount(title)
                    except ValueError: continue
                    if u==unit: candidates.append((n,title))
                candidates.sort()
                if not candidates or (len(candidates)>1 and candidates[0][0]==candidates[1][0]): raise ValueError('기준 일반상품 또는 규격 확인 필요')
                n,title=candidates[0]; rule={'title':title,'base_qty':n,'unit':unit,'qty':qty,'method':'proportional','amount':qty}
            row['reference']=rule['title']
            if (unit,qty)!=(rule['unit'],dec(rule['qty'])): raise ValueError('장보기 판매 규격 불일치 — 가격책정 규칙 확인')
            prices=normal.get(rule['title'],[])
            if len(prices)!=1: raise ValueError('기준 일반상품 없음 또는 중복')
            price=dec(prices[0]); method=rule['method']; n=dec(rule['base_qty']); amount=dec(rule['amount'])
            # Seed special conversions are deliberate, from the user's pricing workbook.
            if method=='weight': equivalent=price/n*amount
            elif method=='ratio': equivalent=price/amount
            else: equivalent=price/n*qty
            row['comparison']=float(equivalent)
            if method=='fixed':
                if amount!=int(amount) or amount<dec(settings['minimum']): raise ValueError('고정 판매가가 정수가 아니거나 최소 판매가보다 낮음')
                rec=amount
            else:
                rec=(equivalent+dec(settings['pack']))/(1-rate)
                rec=max(dec(settings['minimum']), (rec/dec(settings['round'])).to_integral_value(rounding=ROUND_CEILING)*dec(settings['round']))
            rec=int(rec); row['recommended']=rec
            low,high=option_bounds(base)
            if rec>high:
                if dec(high)<=equivalent: raise ValueError('상한선 판매가가 기준 일반상품과 동일하거나 낮음')
                row.update(apply=high,status='상한선 적용')
            elif rec<low: raise ValueError('옵션가 하한선 미달')
            else: row.update(apply=rec,status='정상')
        except (ValueError,ArithmeticError,TypeError,KeyError) as e: row['reason']=str(e)
        results.append(row)
    # Duplicates must get identical final sale prices. If one cannot be priced, block all matching duplicates.
    groups=defaultdict(list)
    for row in results: groups[norm(row['name'])].append(row)
    for group in groups.values():
        if len(group)>1 and (any(r['apply'] is None for r in group) or len({r['apply'] for r in group})>1):
            for r in group: r.update(apply=None,status='확인 필요',reason='중복 카테고리 가격 또는 규격 확인 필요: '+r['reason'])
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

SEED = [{'name': '로메인 잎', 'title': '채소팜 잎로메인 로메인 상추 500g', 'base_qty': 500, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '통로메인', 'title': '채소팜 통로메인 로메인 상추 500g', 'base_qty': 500, 'unit': '통', 'qty': 1, 'method': 'weight', 'amount': 100}, {'name': '치커리(청)', 'title': '채소팜 치커리 500g 청치커리', 'base_qty': 500, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '적치커리', 'title': '채소팜 적치커리 500g', 'base_qty': 500, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '쌈케일', 'title': '채소팜 케일 300g 쌈케일', 'base_qty': 300, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '적근대', 'title': '채소팜 적근대 500g', 'base_qty': 500, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '적겨자', 'title': '채소팜 적겨자 500g', 'base_qty': 500, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '다채(비타민)', 'title': '채소팜 다채 300g 비타민채소', 'base_qty': 300, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '쌈샐러리', 'title': '채소팜 쌈샐러리 300g', 'base_qty': 300, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '쌈추', 'title': '채소팜 쌈추 500g', 'base_qty': 500, 'unit': 'g', 'qty': 50, 'method': 'proportional', 'amount': 50}, {'name': '당귀잎', 'title': '채소팜 당귀잎 500g', 'base_qty': 500, 'unit': 'g', 'qty': 50, 'method': 'proportional', 'amount': 50}, {'name': '와일드루꼴라', 'title': '채소팜 와일드루꼴라 100g 베이비루꼴라', 'base_qty': 100, 'unit': 'g', 'qty': 50, 'method': 'proportional', 'amount': 50}, {'name': '루꼴라', 'title': '채소팜 루꼴라 250g 루콜라 로케트', 'base_qty': 250, 'unit': 'g', 'qty': 50, 'method': 'proportional', 'amount': 50}, {'name': '엔다이브', 'title': '채소팜 엔다이브 100g', 'base_qty': 100, 'unit': '통', 'qty': 1, 'method': 'weight', 'amount': 100}, {'name': '청경채', 'title': '채소팜 청경채 500g', 'base_qty': 500, 'unit': 'g', 'qty': 150, 'method': 'proportional', 'amount': 150}, {'name': '시금치', 'title': '채소팜 시금치 500g', 'base_qty': 500, 'unit': 'g', 'qty': 200, 'method': 'proportional', 'amount': 200}, {'name': '라디치오', 'title': '채소팜 라디치오 1통 이탈리안치커리 (약350g)', 'base_qty': 1, 'unit': '통', 'qty': 1, 'method': 'proportional', 'amount': 1}, {'name': '알배추', 'title': '채소팜 알배추 알배기 쌈배추 1통 (약500g)', 'base_qty': 1, 'unit': '통', 'qty': 1, 'method': 'proportional', 'amount': 1}, {'name': '바질', 'title': '채소팜 생바질 스위트 바질 잎 100g', 'base_qty': 100, 'unit': 'g', 'qty': 30, 'method': 'proportional', 'amount': 30}, {'name': '딜', 'title': '채소팜 딜 100g 허브딜 dill', 'base_qty': 100, 'unit': 'g', 'qty': 30, 'method': 'proportional', 'amount': 30}, {'name': '처빌', 'title': '채소팜 처빌 100g', 'base_qty': 100, 'unit': 'g', 'qty': 30, 'method': 'proportional', 'amount': 30}, {'name': '차이브', 'title': '채소팜 차이브 100g', 'base_qty': 100, 'unit': 'g', 'qty': 30, 'method': 'proportional', 'amount': 30}, {'name': '로즈마리', 'title': '채소팜 로즈마리 허브 생잎 100g', 'base_qty': 100, 'unit': 'g', 'qty': 20, 'method': 'proportional', 'amount': 20}, {'name': '타임', 'title': '채소팜 타임 허브 생잎 100g', 'base_qty': 100, 'unit': 'g', 'qty': 20, 'method': 'proportional', 'amount': 20}, {'name': '이탈리안파슬리', 'title': '채소팜 이탈리안파슬리 100g 이태리파슬리 향나물', 'base_qty': 100, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '파세리', 'title': '채소팜 파세리 500g 생파슬리', 'base_qty': 500, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '고수', 'title': '채소팜 고수 100g 향신료 고수나물 고수풀 향채', 'base_qty': 100, 'unit': 'g', 'qty': 50, 'method': 'proportional', 'amount': 50}, {'name': '레몬', 'title': '채소팜 레몬 1개', 'base_qty': 1, 'unit': '개', 'qty': 2, 'method': 'proportional', 'amount': 2}, {'name': '오렌지', 'title': '채소팜 오렌지 1개', 'base_qty': 1, 'unit': '개', 'qty': 1, 'method': 'proportional', 'amount': 1}, {'name': '자몽', 'title': '채소팜 자몽 1개', 'base_qty': 1, 'unit': '개', 'qty': 1, 'method': 'proportional', 'amount': 1}, {'name': '브로콜리니', 'title': '채소팜 브로콜리니 200g 제주산', 'base_qty': 200, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '아스파라거스', 'title': '채소팜 생 아스파라거스 250g 호주산', 'base_qty': 250, 'unit': 'g', 'qty': 50, 'method': 'proportional', 'amount': 50}, {'name': '방울양배추', 'title': '채소팜 방울양배추 미니양배추 500g', 'base_qty': 500, 'unit': 'g', 'qty': 50, 'method': 'proportional', 'amount': 50}, {'name': '샬롯', 'title': '채소팜 샬롯 미니양파 자색양파 300g', 'base_qty': 300, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '그린빈', 'title': '채소팜 그린빈 그린빈스 생 500g', 'base_qty': 500, 'unit': 'g', 'qty': 100, 'method': 'proportional', 'amount': 100}, {'name': '청피망', 'title': '채소팜 청피망 1봉 (약500g)', 'base_qty': 3, 'unit': '통', 'qty': 1, 'method': 'ratio', 'amount': 3}, {'name': '양송이', 'title': '채소팜 양송이 1팩 (약500g)', 'base_qty': 500, 'unit': 'g', 'qty': 50, 'method': 'proportional', 'amount': 50}, {'name': '느타리', 'title': '채소팜 느타리버섯 1팩', 'base_qty': 1, 'unit': '팩', 'qty': 1, 'method': 'proportional', 'amount': 1}, {'name': '팽이', 'title': '채소팜 팽이버섯 1봉', 'base_qty': 1, 'unit': '봉', 'qty': 2, 'method': 'proportional', 'amount': 2}, {'name': '흙당근', 'title': '채소팜 흙당근 200g', 'base_qty': 200, 'unit': '개', 'qty': 2, 'method': 'weight', 'amount': 200}, {'name': '가지', 'title': '채소팜 가지 1개', 'base_qty': 1, 'unit': '개', 'qty': 1, 'method': 'proportional', 'amount': 1}, {'name': '백오이', 'title': '채소팜 백오이 1개', 'base_qty': 1, 'unit': '개', 'qty': 1, 'method': 'proportional', 'amount': 1}, {'name': '쥬키니', 'title': '채소팜 쥬키니호박 쥬키니 주키니 1개', 'base_qty': 1, 'unit': '개', 'qty': 1, 'method': 'proportional', 'amount': 1}]
