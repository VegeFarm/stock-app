"""Market-only option edit planning; existing stock-only route remains independent."""
from collections import defaultdict
from decimal import Decimal
import market


def integer(value, name, minimum=0, maximum=99999999):
    try:
        d=Decimal(str(value))
        if not d.is_finite() or d!=int(d) or not minimum<=d<=maximum: raise ValueError()
        return int(d)
    except (ValueError,TypeError,ArithmeticError):
        raise ValueError(f'{name}: {minimum}~{maximum} 사이 정수를 입력하세요.')


def label(value):
    if not isinstance(value,str) or not value.strip() or any(c in value for c in '\n\r\t'):
        raise ValueError('옵션명은 빈칸이나 줄바꿈 없이 입력하세요.')
    value=value.strip()
    if len(value)>50: raise ValueError('옵션명은 50자 이내로 입력하세요.')
    market.spec_amount(value)
    return value


def snapshot(rows):
    return [{'id':str(r['id']),'label':r['label'],'stock':integer(r['stock'],'재고'),
             'price':integer(r['price'],'옵션가',-99999999),'enabled':bool(r['enabled'])} for r in rows]


def plan(rows, edits, additions, matcher):
    if not rows or len({r['product'] for r in rows})!=1 or len(rows)!=len(edits):
        raise ValueError('한 카테고리의 전체 옵션을 다시 불러오세요.')
    old=snapshot(rows); desired=[]; changes=[]
    for prev,edit in zip(old,edits):
        if bool(edit.get('삭제',False)):
            if prev['stock']!=0: raise ValueError(f"{prev['label']}: 먼저 재고를 0으로 적용한 뒤 삭제하세요.")
            changes.append({'구분':'삭제','변경 전':prev['label'],'변경 후':'','재고':0}); continue
        text=edit['옵션명']; stock=integer(edit['변경 재고'],'변경 재고')
        if text!=prev['label']:
            text=label(text)
            a=market.market_match(prev['label'],matcher); b=market.market_match(text,matcher)
            same=bool(a[1] and b[1] and a[0]==b[0])
            try: same=same and market.spec_amount(prev['label'])==market.spec_amount(text)
            except ValueError: same=False
            # Structural change for a different item or quantity must create a new option.
            if not same:
                if prev['stock']!=0 or stock!=0: raise ValueError(f"{prev['label']}: 상품/규격 변경은 기존 재고와 변경 재고를 먼저 0으로 적용하세요.")
                desired.append({'id':None,'label':text,'stock':0,'price':prev['price'],'enabled':prev['enabled']})
                changes.append({'구분':'상품/규격 변경 (신규 옵션)','변경 전':prev['label'],'변경 후':text,'재고':0}); continue
            if prev['stock']!=0 or stock!=0:
                raise ValueError(f"{prev['label']}: 옵션명 변경 전 재고를 0으로 적용하세요. 네이버에서 옵션번호가 바뀔 수 있습니다.")
            changes.append({'구분':'옵션명 변경','변경 전':prev['label'],'변경 후':text,'재고':stock})
        if stock!=prev['stock']: changes.append({'구분':'재고 변경','변경 전':f"{prev['label']} / {prev['stock']}",'변경 후':str(stock),'재고':stock})
        desired.append({**prev,'label':text,'stock':stock})
    for row in additions:
        raw=row.get('신규 옵션명')
        if raw is None or not str(raw).strip(): continue
        text=label(raw); price=integer(row.get('추가금액'),'추가금액',-99999999)
        desired.append({'id':None,'label':text,'stock':0,'price':price,'enabled':True})
        changes.append({'구분':'추가','변경 전':'','변경 후':text,'재고':0})
    if not desired: raise ValueError('카테고리의 마지막 옵션은 삭제할 수 없습니다.')
    names=[r['label'].strip() for r in desired]
    if len(set(names))!=len(names): raise ValueError('동일 옵션명이 중복됩니다.')
    if any(r['id'] is None and r['label'] in {o['label'] for o in old} for r in desired):
        raise ValueError('새 옵션명은 기존 옵션과 같을 수 없습니다. 기존 옵션을 그대로 편집하세요.')
    structural=any(r['구분']!='재고 변경' for r in changes)
    # Full replacement and stock edits are separate transactions.
    if structural and any(r['구분']=='재고 변경' for r in changes):
        raise ValueError('옵션 구성 변경과 재고 변경은 따로 적용하세요. 먼저 재고를 변경하고 다시 불러오세요.')
    return {'product':str(rows[0]['product']),'expected':old,'desired':desired,'changes':changes,'structural':structural}


def excel_prices(ws,header,rows):
    cols={str(c.value).strip():c.column for c in ws[header] if c.value is not None}
    if '옵션가' not in cols: raise ValueError('옵션가 열이 포함된 수정양식이 필요합니다.')
    groups=defaultdict(list)
    for r in rows: groups[r['row']].append(r)
    for n,group in groups.items():
        prices=market.lines(ws.cell(n,cols['옵션가']).value)
        if len(prices)!=len(group): raise ValueError('옵션가 행 길이 불일치')
        for r in group: r['price']=integer(prices[r['index']],'옵션가',-99999999)
    return rows


def export_excel(ws,header,rows,edit_plan):
    """Build a single-parent draft; preserve all unrelated cells and option alignment.
    Blank IDs for new options are tentative until verified in the seller portal.
    """
    current=[r for r in rows if r['product']==edit_plan['product']]
    if snapshot(current)!=edit_plan['expected']: raise ValueError('원본 엑셀과 변경 기준 불일치')
    if not current: raise ValueError('수정할 상품이 없습니다.')
    n=current[0]['row']; cols={str(c.value).strip():c.column for c in ws[header] if c.value is not None}
    if edit_plan['structural']:
        desired=edit_plan['desired']
        fields={'옵션번호':[r['id'] or '' for r in desired], '옵션값':[r['label'] for r in desired],
                '옵션가':[str(r['price']) for r in desired], '옵션 재고수량':[str(r['stock']) for r in desired],
                '옵션 사용여부':['Y' if r['enabled'] else 'N' for r in desired]}
        for k,values in fields.items(): ws.cell(n,cols[k]).value='\n'.join(values)
    else:
        old={r['id']:r['stock'] for r in edit_plan['expected']}
        inc={(edit_plan['product'],r['id']):r['stock']-old[r['id']] for r in edit_plan['desired']}
        market.apply_excel_option_deltas(ws,current,inc)
    for idx in range(ws.max_row,header,-1):
        if idx!=n: ws.delete_rows(idx)




def editor_edits(original, state):
    """Translate Streamlit original-row deltas before any row deletion shifts positions."""
    deleted={int(i) for i in state.get('deleted_rows',[])}
    edited=state.get('edited_rows',{})
    if not deleted.issubset(range(len(original))): raise ValueError('선택 행이 변경되었습니다. 다시 불러오세요.')
    if state.get('added_rows'): raise ValueError('신규 옵션은 천원의 장보기 → 상품목록 관리 → 상품 추가에서 입력하세요. 이 표에 추가한 행은 삭제해 주세요.')
    out=[]
    for i,row in enumerate(original):
        delta=edited.get(i,edited.get(str(i),{}))
        out.append({**row,**{k:v for k,v in delta.items() if k in ('옵션명','변경 재고')},'삭제':i in deleted or bool(delta.get('삭제',row.get('삭제',False)))})
    return out


def option_identity(row):
    return str(row['product']),str(row['id'])


def export_price_stock(ws,header,rows,results,prices,stocks,*,force_zero=False,manual_overrides=None, manual_price_overrides=None):
    """One seller-center modification sheet, only changed market parent rows.

    Prices are full selling prices, stocks are absolute. No structural edits.
    Check every parent before mutating the sheet. Original IDs/labels/usage,
    other columns, base price and multiline positions remain untouched.
    Explicit force_zero also zeros unresolved, disabled and bulk-managed options.
    """
    import market_pricing as mp
    cols={str(c.value).strip():c.column for c in ws[header] if c.value is not None}
    required={'상품번호','판매가','옵션가','옵션 재고수량','옵션번호','옵션값'}
    if not required.issubset(cols): raise ValueError('가격·재고 수정양식에 필요한 열이 없습니다.')
    source={option_identity(r):r for r in rows}
    calc={option_identity(r):r for r in results}
    if len(source)!=len(rows) or len(calc)!=len(results) or set(source)!=set(calc):
        raise ValueError('원본 옵션과 가격 계산 결과가 일치하지 않습니다.')
    manual_overrides=validate_stock_overrides(manual_overrides or {},source)
    manual_price_overrides=validate_price_overrides(manual_price_overrides or {},calc)
    prices=effective_prices(prices,calc,manual_price_overrides)
    if (set(prices)|set(stocks))-set(source): raise ValueError('원본에 없는 옵션입니다.')
    groups=defaultdict(list)
    for r in rows: groups[r['row']].append(r)
    writes={}
    for n,group in groups.items():
        group=sorted(group,key=lambda r:r['index'])
        base=integer(ws.cell(n,cols['판매가']).value,'기본 판매가',1)
        if str(ws.cell(n,cols['상품번호']).value).strip()!=str(group[0]['product']):
            raise ValueError('상품번호가 원본과 다릅니다.')
        ids=market.lines(ws.cell(n,cols['옵션번호']).value)
        labels=market.lines(ws.cell(n,cols['옵션값']).value)
        old_prices=market.lines(ws.cell(n,cols['옵션가']).value)
        old_stocks=market.lines(ws.cell(n,cols['옵션 재고수량']).value)
        if not len(group)==len(ids)==len(labels)==len(old_prices)==len(old_stocks):
            raise ValueError('옵션 행 길이 불일치')
        extras=old_prices.copy(); quantities=old_stocks.copy()
        for i,r in enumerate(group):
            key=option_identity(r); result=calc[key]
            if (i!=r['index'] or ids[i]!=str(r['id']) or labels[i]!=r['label']
                or integer(old_prices[i],'원본 옵션가',-99999999)!=r['price']
                or integer(old_stocks[i],'원본 재고')!=r['stock']):
                raise ValueError('원본 옵션 정보가 변경되었습니다. 다시 불러오세요.')
            if result.get('base')!=base or result.get('label')!=r['label']:
                raise ValueError('가격 계산 기준이 변경되었습니다. 다시 계산하세요.')
            status=result['status']
            # Explicit validated price overrides bypass automatic price restrictions
            # without changing the underlying rule or the stock calculation.
            if key in manual_price_overrides or status not in ('판매 제한','설정 확인 필요'):
                target=prices.get(key)
                if target is not None:
                    new=integer(target,'적용 판매가')
                    low,high=mp.option_bounds(base)
                    if not low<=new<=high:
                        raise ValueError(f"{r['label']}: 옵션가 허용 범위 {low:,}~{high:,}원 초과 또는 미달")
                    if new-base!=r['price']: extras[i]=str(new-base)
            new_stock=effective_stock(r,result,stocks,manual_overrides,force_zero=force_zero)
            if new_stock!=r['stock']: quantities[i]=str(new_stock)
        price_changed=extras!=old_prices; stock_changed=quantities!=old_stocks
        if price_changed and not any(integer(v,'옵션가',-99999999)==0 for v in extras):
            raise ValueError(group[0]['category']+': 옵션가 0원인 상품이 최소 1개 필요합니다. 판매상품 관리 표에서 추가금액을 최소 1개 0원으로 직접 수정하거나 가격책정 규칙을 변경하세요.')
        if price_changed or stock_changed: writes[n]=(extras if price_changed else None,quantities if stock_changed else None)
    if not writes: raise ValueError('가격 또는 재고 변경 대상이 없습니다.')
    for n,(extras,quantities) in writes.items():
        if extras is not None: ws.cell(n,cols['옵션가']).value='\n'.join(extras)
        if quantities is not None: ws.cell(n,cols['옵션 재고수량']).value='\n'.join(quantities)
    for n in range(ws.max_row,header,-1):
        if n not in writes: ws.delete_rows(n)
    return len(writes)



def load_bulk_products():
    """Read the same persistent products list as stock.render_bulk_stock_page.

    No writes, no hard-coded defaults, no repo-root legacy config fallback.
    A broken existing config fails closed rather than enabling restocks.
    """
    import os, json
    from pathlib import Path
    from config import APP_DATA_DIR
    root=Path(os.environ.get('STOCKAPP_DATA_DIR') or str(Path(APP_DATA_DIR)/'stock_bulk'))
    errors=[]
    for path in (root/'stock_config.json',root/'stock_config.bak.json'):
        try:
            cfg=json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(cfg,dict) or not isinstance(cfg.get('products',[]),list):
                raise ValueError('상품목록 형식 오류')
            products=cfg.get('products',[])
            if any(not isinstance(p,dict) or not str(p.get('name') or '').strip() for p in products):
                raise ValueError('상품목록 항목 오류')
            return products
        except FileNotFoundError: continue
        except (OSError,ValueError,TypeError) as e: errors.append(str(e))
    if errors: raise ValueError('재고일괄변경 상품목록 읽기 실패 — 자동 재고 0/100 설정을 건너뜁니다.')
    return []  # same as bulk stock's unconfigured default


def bulk_managed(option,reference,products,matcher):
    """Conservative exclusion by the bulk product's literal pattern or mapped identity."""
    import market_pricing as mp
    texts=[market.option_text(option['label']),reference.get('title','')]
    identities={mp.norm(d) for t in texts for d,ok,_ in [market.market_match(t,matcher)] if ok}
    for p in products:
        name=str(p.get('name') or '').strip()
        kw=str(p.get('keyword') or name).strip()
        if kw and any(kw in t for t in texts): return True
        if name and mp.norm(name) in identities: return True
        # Alias labels (e.g. bulk 미니양배추 and general 방울양배추) resolve via existing mapping.
        for t in (name,kw):
            if not t: continue
            d,ok,_=market.market_match(t,matcher)
            if ok and mp.norm(d) in identities: return True
    return False


def automatic_prices(results):
    """Return final selling prices without depending on an editor or widget state."""
    import market_pricing as mp
    prices={}
    for r in results:
        if r['status'] not in ('정상','상한선 적용'): continue
        if r.get('apply') is None: raise ValueError(f"{r['label']}: 적용 판매가 없음. 설정을 확인하세요.")
        price=integer(r['apply'],'적용 판매가')
        low,high=mp.option_bounds(r['base'])
        if not low<=price<=high:
            raise ValueError(f"{r['label']}: 적용 판매가는 {low:,}~{high:,}원 범위여야 합니다.")
        prices[option_identity(r)]=price
    return prices


def applied_price_colors(results,prices,manual_price_overrides=None):
    """Per option, compare the exported price (not the uncapped recommendation)."""
    colors={}
    for r in results:
        key=option_identity(r); target=prices.get(key); current=r.get('current')
        if (key not in (manual_price_overrides or {}) and r['status'] not in ('정상','상한선 적용')) or target is None or current is None:
            colors[key]=''
        else:
            colors[key]='#38BDF8' if target>current else '#F4A6C1' if target<current else ''
    return colors


def bulk_membership(rows,results,normal,bulk_products,matcher):
    """One membership map for both table styling and the inventory exclusion.

    Even restricted or unresolved options can be identified by their option label.
    When available, the actual pricing reference title is also considered.
    """
    if bulk_products is None: return {}
    by_key={option_identity(r):r for r in results}
    refs={str(r['product']):r for r in normal}
    out={}
    for row in rows:
        key=option_identity(row); calc=by_key[key]
        ref=refs.get(str(calc.get('reference_id') or calc.get('stock_reference_id') or ''),{})
        out[key]=bulk_managed(row,ref,bulk_products,matcher)
    return out


def normal_stock_tooltips(rows,results,normal,matcher,managed):
    """Read-only, same mapped product identity as pricing; no fuzzy or API lookup."""
    import json
    import market_pricing as mp
    def identity(text):
        name,ok,_=market.market_match(text,matcher)
        return mp.norm(name) if ok else ''
    groups=defaultdict(list)
    refs={str(r['product']):r for r in normal}
    for r in normal:
        ident=identity(r['title'])
        if ident: groups[ident].append(r)
    by_key={option_identity(r):r for r in results}
    out={}
    for row in rows:
        key=option_identity(row)
        if not managed.get(key,False): continue
        calc=by_key.get(key,{})
        ref=refs.get(str(calc.get('reference_id') or calc.get('stock_reference_id') or ''))
        ident=identity(row['label'])
        candidates=groups.get(ident,[]) if ident else []
        if not candidates and ref is not None and (not ident or identity(ref['title'])==ident):
            candidates=groups.get(identity(ref['title']),[]) or [ref]
        items=[{'title':str(r['title']),'stock':r.get('stock')} for r in candidates]
        message='' if items else '연결된 일반상품 없음 (상품명 매칭 확인 필요)'
        out[key]=json.dumps({'items':items,'message':message},ensure_ascii=False)
    return out


def automatic_stock_plan(rows,results,normal,bulk_products,matcher,*,managed=None):
    """Return (stocks, shortages) for this manual workbook; no API writes.

    Threshold uses the exact pricing reference ID. Fixed-price items retain stock.
    Missing/invalid reference stock, unresolved settings, bulk-managed and disabled options
    keep the original stock. Restriction always wins, including bulk-managed items.
    """
    if managed is None: managed=bulk_membership(rows,results,normal,bulk_products,matcher)
    by_key={option_identity(r):r for r in results}
    refs={str(r['product']):r for r in normal}
    out={}; shortages=set()
    for row in rows:
        key=option_identity(row); calc=by_key[key]
        status=calc['status']; stock=row['stock']
        if status=='판매 제한': stock=0
        elif status in ('정상','상한선 적용') and calc.get('method')!='fixed' and row.get('enabled',True) and bulk_products is not None and not managed.get(key,False):
            ref=refs.get(str(calc.get('reference_id') or calc.get('stock_reference_id') or ''))
            if ref is not None and ref.get('stock') is not None:
                try:
                    available=integer(ref['stock'],'기준 일반상품 재고')
                except ValueError:
                    available=None
                if available is not None:
                    stock=100 if available>=21 else 0
                    if available<=20: shortages.add(key)
        out[key]=stock
    return out,shortages


def automatic_stocks(rows,results,normal,bulk_products,matcher,*,managed=None):
    # Preserve the stock-only interface for callers that do not need display reasons.
    return automatic_stock_plan(rows,results,normal,bulk_products,matcher,managed=managed)[0]


def validate_stock_overrides(overrides,known):
    """Validate explicitly edited stock; identity is parent product + option ID."""
    if set(overrides)-set(known): raise ValueError('원본에 없는 재고 수정 옵션입니다.')
    return {key:integer(value,'직접 수정 재고') for key,value in overrides.items()}


def effective_stock(row,calc,stocks,overrides,*,force_zero=False):
    key=option_identity(row)
    if force_zero: return 0
    if key in overrides: return integer(overrides[key],'직접 수정 재고')
    if calc['status']=='판매 제한': return 0
    if calc['status']=='설정 확인 필요' or calc.get('method')=='fixed': return row['stock']
    return integer(stocks.get(key,row['stock']),'변경 재고')


def apply_stock_editor_changes(overrides,edits,keys,automatic):
    """Apply only edited stock cells, atomically, with stable option identities."""
    new=dict(overrides)
    for index,fields in edits.items():
        i=integer(index,'행 번호',0,len(keys)-1)
        if set(fields)!={'변경 재고'}: raise ValueError('변경 재고만 수정할 수 있습니다.')
        key=keys[i]
        value=integer(fields['변경 재고'],'변경 재고')
        if value==automatic[key]: new.pop(key,None)
        else: new[key]=value
    return new


def validate_extra(value, calc):
    """Validate a manual additional amount against the original parent base."""
    import market_pricing as mp
    extra=integer(value,'추가금액',-99999999)
    base=integer(calc.get('base'),'기본 판매가',1)
    low,high=mp.option_bounds(base)
    if not low<=base+extra<=high:
        raise ValueError(f"{calc['label']}: 추가금액은 {low-base:,}~{high-base:,}원 범위여야 합니다. (기본 판매가 {base:,}원)")
    return extra


def validate_price_overrides(overrides, known):
    if set(overrides)-set(known): raise ValueError('원본에 없는 가격 수정 옵션입니다.')
    return {key:validate_extra(value,known[key]) for key,value in overrides.items()}


def effective_prices(automatic, known, overrides):
    prices=dict(automatic)
    for key,extra in validate_price_overrides(overrides,known).items():
        prices[key]=known[key]['base']+extra
    return prices


def effective_extra(row, calc, prices):
    key=option_identity(row)
    return prices[key]-calc['base'] if key in prices else row['price']


def apply_sales_editor_changes(stock_overrides, price_overrides, edits, keys, automatic, known, *, force_zero=False):
    """Apply both editable columns atomically, keyed by parent + option ID."""
    new_stocks=dict(stock_overrides)
    new_prices=dict(price_overrides)
    for index,fields in edits.items():
        i=integer(index,'행 번호',0,len(keys)-1)
        if not isinstance(fields,dict) or not set(fields).issubset({'추가금액','변경 재고'}):
            raise ValueError('추가금액과 변경 재고만 수정할 수 있습니다.')
        key=keys[i]
        if '추가금액' in fields:
            # An explicit choice persists even if it equals the current automatic value.
            new_prices[key]=validate_extra(fields['추가금액'],known[key])
        if '변경 재고' in fields:
            if force_zero: raise ValueError('모든 재고 0 적용 중에는 재고를 수정할 수 없습니다.')
            value=integer(fields['변경 재고'],'변경 재고')
            if value==automatic[key]: new_stocks.pop(key,None)
            else: new_stocks[key]=value
    return new_stocks,new_prices
