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


def push_structure(plan):
    return market.relay_call('/naver/market/options/structure', {k:plan[k] for k in ('product','expected','desired')})


def editor_edits(original, state):
    """Translate Streamlit original-row deltas before any row deletion shifts positions."""
    deleted={int(i) for i in state.get('deleted_rows',[])}
    edited=state.get('edited_rows',{})
    if not deleted.issubset(range(len(original))): raise ValueError('선택 행이 변경되었습니다. 다시 불러오세요.')
    if state.get('added_rows'): raise ValueError('신규 옵션은 아래 상품 추가 표에서 입력하세요. 위 표에서 추가한 행은 삭제해 주세요.')
    out=[]
    for i,row in enumerate(original):
        delta=edited.get(i,edited.get(str(i),{}))
        out.append({**row,**{k:v for k,v in delta.items() if k in ('옵션명','변경 재고')},'삭제':i in deleted})
    return out
