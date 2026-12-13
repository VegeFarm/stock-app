"""Catalog structural edits using a previously imported seller-center workbook.

The saved catalog contains IDs/names only; a real workbook is required for manual
exports. Never treat an exported draft as a verified seller-center snapshot.
"""
import io
import os
import re
import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo
from openpyxl import load_workbook
import market
import market_sales as ms
import market_pricing as mp


def _path():
    return market.config_path().with_name('market_edit_template.xlsx')


def _open(data,cfg):
    wb=load_workbook(io.BytesIO(data))
    try:
        ws=wb.active
        header=next((r for r in range(1,min(ws.max_row,15)+1)
                     if {'상품번호','옵션번호'}.issubset({c.value for c in ws[r]})),None)
        if header is None: raise ValueError('스마트스토어 상품 수정양식이 필요합니다.')
        rows,_=market.excel_options(ws,header,cfg)
        if not rows: raise ValueError('장보기 옵션이 없습니다.')
        ms.excel_prices(ws,header,rows)
        cols={str(c.value).strip():c.column for c in ws[header] if c.value is not None}
        if not {'상품번호','판매가','옵션형태','옵션번호','옵션값','옵션가','옵션 재고수량','옵션 사용여부'}.issubset(cols):
            raise ValueError('옵션 구성 수정에 필요한 열이 없습니다.')
        for n in {r['row'] for r in rows}:
            if ws.cell(n,cols['옵션형태']).value!='조합형': raise ValueError('조합형 옵션만 지원합니다.')
        return wb,ws,header,cols,rows
    except Exception:
        wb.close(); raise


def _trim(ws,header,cols,keep):
    # Preserve the seller-center header, instructions and all cells in affected rows.
    for n in range(ws.max_row,header,-1):
        v=str(ws.cell(n,cols['상품번호']).value or '').strip()
        if v.isdigit() and n not in keep: ws.delete_rows(n)


def _bytes(wb):
    out=io.BytesIO(); wb.save(out); return out.getvalue()


def save_template(data,cfg):
    """Persist only registered market parent rows. Never save incomplete uploads."""
    wb,ws,header,cols,rows=_open(data,cfg)
    try:
        _trim(ws,header,cols,{r['row'] for r in rows})
        payload=_bytes(wb)
    finally: wb.close()
    p=_path(); p.parent.mkdir(parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(dir=p.parent,prefix='market_template_',suffix='.tmp')
    try:
        with os.fdopen(fd,'wb') as f: f.write(payload)
        os.replace(name,p)
    finally:
        if os.path.exists(name): os.unlink(name)


def invalidate_template():
    """Archive stale edit workbook before an automatic price/stock write."""
    p=_path()
    if p.exists():
        backup=p.with_name('market_edit_template.before_auto_price_stock.xlsx')
        os.replace(p,backup)


def _signature(rows):
    return sorted((str(r['product']),str(r['id']),r['label'],bool(r['enabled'])) for r in rows)


def read_template(cfg):
    p=_path()
    if not p.exists(): raise ValueError('저장된 수정양식이 없습니다. 위 수동 가져오기 또는 판매상품 관리에서 최신 수정양식을 한 번 불러오세요.')
    data=p.read_bytes()
    wb,ws,header,cols,rows=_open(data,cfg)
    try:
        if _signature(rows)!=_signature(cfg['options']):
            raise ValueError('저장된 수정양식과 상품목록이 다릅니다. 최신 수정양식을 불러와 상품목록을 저장하세요.')
    finally: wb.close()
    return data,datetime.fromtimestamp(p.stat().st_mtime,ZoneInfo('Asia/Seoul')).strftime('%Y-%m-%d %H:%M:%S')


def _group(row,matcher):
    return market.catalog_items({'options':[row]},matcher)[0]['group']


def _clean_text(text):
    return re.sub(r'\s+',' ',market.option_text(text)).strip().casefold()


def _next_label(rows,text):
    text=market.option_text(ms.label(text))
    if ',' in text: raise ValueError('한 개의 조합형 옵션값에는 쉼표를 넣을 수 없습니다.')
    prefixes=[int(m.group(1)) for r in rows if (m:=re.match(r'^\s*(\d+)\s*[.)]',r['label']))]
    return ms.label(f'{max(prefixes)+1}. {text}' if prefixes else text)


def prepare_add(rows,cfg,category,text,stock,matcher):
    if category not in cfg['categories']: raise ValueError('카테고리 상품번호를 먼저 저장하세요.')
    p=cfg['categories'][category]; selected=[r for r in rows if r['product']==p]
    if not selected: raise ValueError('선택한 카테고리의 기존 옵션이 없습니다.')
    text=ms.label(text); stock=ms.integer(stock,'재고 설정')
    new_label=_next_label(selected,text)
    new={'id':None,'label':new_label,'stock':stock,'price':0,'enabled':True,'product':p,'category':category}
    group=_group(new,matcher)
    for r in rows:
        if _clean_text(r['label'])==_clean_text(new_label) or _group(r,matcher)==group:
            raise ValueError(f"이미 등록된 상품입니다: {r['category']} / {r['label']}. 카테고리 변경 기능을 이용하세요.")
    return p,ms.snapshot(selected)+[{k:new[k] for k in ('id','label','stock','price','enabled')}]


def _base(ws,cols,rows,p):
    n=next(r['row'] for r in rows if r['product']==p)
    return ms.integer(ws.cell(n,cols['판매가']).value,'기본 판매가',1)


def _write(ws,cols,rows,p,desired):
    n=next(r['row'] for r in rows if r['product']==p)
    if not desired: raise ValueError('카테고리의 마지막 옵션은 삭제할 수 없습니다.')
    if len(desired)>500: raise ValueError('옵션 수가 500개를 초과합니다.')
    names=[r['label'] for r in desired]
    if len(set(names))!=len(names): raise ValueError('동일 옵션명이 중복됩니다.')
    base=_base(ws,cols,rows,p); low,high=mp.option_bounds(base)
    if not any(r['price']==0 for r in desired): raise ValueError('옵션가 0원인 상품이 최소 1개 필요합니다. 가격책정 규칙을 먼저 확인하세요.')
    for r in desired:
        if not low<=base+r['price']<=high: raise ValueError(f"{r['label']}: 대상 카테고리 옵션가 허용 범위를 벗어납니다.")
        ms.integer(r['stock'],'재고')
    fields={'옵션번호':[str(r['id']) if r['id'] is not None else '추가' for r in desired],
            '옵션값':names,'옵션가':[str(r['price']) for r in desired],
            '옵션 재고수량':[str(r['stock']) for r in desired],
            '옵션 사용여부':['Y' if r['enabled'] else 'N' for r in desired]}
    for k,v in fields.items(): ws.cell(n,cols[k]).value='\n'.join(v)
    return n


def export_add(data,cfg,category,text,stock,matcher):
    wb,ws,header,cols,rows=_open(data,cfg)
    try:
        if _signature(rows)!=_signature(cfg['options']): raise ValueError('상품목록과 수정양식 불일치')
        p,desired=prepare_add(rows,cfg,category,text,stock,matcher)
        n=_write(ws,cols,rows,p,desired); _trim(ws,header,cols,{n})
        return _bytes(wb),desired[-1]
    finally: wb.close()


def export_move(data,cfg,source_key,target,matcher):
    """Move after source stock is zero, or generate a separate zero-stock prerequisite.

    Omitting a source ID is a structural draft, not proof of seller-side deletion.
    If the destination already contains the identical option, keep it untouched.
    """
    wb,ws,header,cols,rows=_open(data,cfg)
    try:
        if _signature(rows)!=_signature(cfg['options']): raise ValueError('상품목록과 수정양식 불일치')
        src=next((r for r in rows if market.option_key(r)==tuple(source_key)),None)
        if src is None: raise ValueError('이동할 옵션을 다시 선택하세요.')
        p=src['product']; dest=cfg['categories'].get(target)
        if not dest or dest==p: raise ValueError('다른 카테고리를 선택하세요.')
        source_rows=[r for r in rows if r['product']==p]; target_rows=[r for r in rows if r['product']==dest]
        if len(source_rows)<=1 or not target_rows: raise ValueError('기존 카테고리의 마지막 옵션은 이동할 수 없습니다.')
        group=_group(src,matcher)
        candidates=[r for r in target_rows if _group(r,matcher)==group or _clean_text(r['label'])==_clean_text(src['label'])]
        same=[r for r in candidates if _clean_text(r['label'])==_clean_text(src['label'])]
        if candidates and (len(candidates)!=1 or len(same)!=1):
            raise ValueError('이동할 카테고리에 동일 품목의 다른 옵션이 있습니다. 규격과 원산지를 확인하세요.')
        if src['stock']:
            # Existing option stays in place; only stock is changed in this first draft.
            n=src['row']; quantities=market.lines(ws.cell(n,cols['옵션 재고수량']).value)
            quantities[src['index']]='0'; ws.cell(n,cols['옵션 재고수량']).value='\n'.join(quantities)
            _trim(ws,header,cols,{n})
            return _bytes(wb),{'step':'zero','source':src,'existing':same[0] if same else None}
        source_desired=[r for r in ms.snapshot(source_rows) if r['id']!=src['id']]
        keep={_write(ws,cols,rows,p,source_desired)}
        new=None
        if not same:
            new={'id':None,'label':_next_label(target_rows,src['label']),'stock':0,
                 'price':_base(ws,cols,rows,p)+src['price']-_base(ws,cols,rows,dest),'enabled':src['enabled']}
            keep.add(_write(ws,cols,rows,dest,ms.snapshot(target_rows)+[new]))
        _trim(ws,header,cols,keep)
        return _bytes(wb),{'step':'move','source':src,'existing':same[0] if same else None,'new':new}
    finally: wb.close()


def apply_auto_add(cfg,category,text,stock,matcher):
    """Existing relay contract: new option at zero, re-read ID, then update stock.
    No blind retry. Server-side full-product safety checks remain in effect.
    """
    if not os.environ.get('RELAY_BASE_URL','').strip() or not os.environ.get('RELAY_SHARED_TOKEN','').strip():
        raise ValueError('네이버 API 중계 연결이 설정되지 않았습니다. 수동 방식으로 이용하세요.')
    live=market.fetch_live_options(cfg)
    p,desired=prepare_add(live,cfg,category,text,stock,matcher)
    old=ms.snapshot([r for r in live if r['product']==p]); new=desired[-1]
    if any(r['stock'] for r in old): raise ValueError('기존 API 안전조건: 선택 카테고리 전체 옵션 재고를 먼저 0으로 설정해야 합니다.')
    market_sales_plan={'product':p,'expected':old,'desired':old+[{**new,'stock':0}]}
    ms.push_structure(market_sales_plan)
    # From here on failure may mean partial success; caller must re-query, never retry automatically.
    live=market.fetch_live_options(cfg)
    found=[r for r in live if r['product']==p and r['label']==new['label']]
    if len(found)!=1 or found[0]['stock']!=0 or found[0]['price']!=0 or not found[0]['enabled']:
        raise ValueError('옵션 추가 후 재조회 결과 불일치. 판매자센터를 확인하세요.')
    current=found[0]
    if stock:
        market.push_live_options([current],absolute={market.option_key(current):stock})
        live=market.fetch_live_options(cfg)
    found=[r for r in live if market.option_key(r)==market.option_key(current) and r['label']==new['label']]
    if len(found)!=1 or found[0]['stock']!=stock or found[0]['price']!=0 or not found[0]['enabled']:
        raise ValueError('신규 옵션 재고 확인 실패. 판매자센터를 확인하세요.')
    if sorted(ms.snapshot([r for r in live if r['product']==p and market.option_key(r)!=market.option_key(current)]),key=lambda r:r['id'])!=sorted(old,key=lambda r:r['id']):
        raise ValueError('기존 옵션 재조회 결과가 달라졌습니다. 판매자센터를 확인하세요.')
    return live


def validate_edit_upload(data,cfg):
    """Require a fresh uploaded workbook covering all registered categories."""
    wb,ws,header,cols,rows=_open(data,cfg)
    try:
        if {r['product'] for r in rows}!=set(cfg['categories'].values()):
            raise ValueError('전체 장보기 카테고리가 포함된 최신 수정양식을 올려주세요.')
        if _signature(rows)!=_signature(cfg['options']):
            raise ValueError('상품목록과 수정양식이 다릅니다. 먼저 위 수동 가져오기에서 상품목록을 업데이트하세요.')
        return rows
    finally: wb.close()


def export_delete(data,cfg,category,keys):
    wb,ws,header,cols,rows=_open(data,cfg)
    try:
        if _signature(rows)!=_signature(cfg['options']): raise ValueError('상품목록과 수정양식 불일치')
        p=cfg['categories'][category]; current=[r for r in rows if r['product']==p]
        keys={tuple(k) for k in keys}; chosen=[r for r in current if market.option_key(r) in keys]
        if not keys or len(chosen)!=len(keys): raise ValueError('삭제할 옵션을 다시 선택하세요.')
        if len(chosen)==len(current): raise ValueError('카테고리의 마지막 옵션은 삭제할 수 없습니다.')
        ids={r['id'] for r in chosen}
        remaining=[r for r in ms.snapshot(current) if r['id'] not in ids]
        if not any(r['price']==0 for r in remaining): raise ValueError('삭제 후 옵션가 0원인 상품이 최소 1개 필요합니다.')
        if any(r['stock'] for r in chosen):
            n=current[0]['row']; quantities=market.lines(ws.cell(n,cols['옵션 재고수량']).value)
            for r in chosen: quantities[r['index']]='0'
            ws.cell(n,cols['옵션 재고수량']).value='\n'.join(quantities); step='zero'
        else:
            n=_write(ws,cols,rows,p,remaining); step='delete'
        _trim(ws,header,cols,{n}); return _bytes(wb),step
    finally: wb.close()


def apply_auto_delete(cfg,category,keys):
    if not os.environ.get('RELAY_BASE_URL','').strip() or not os.environ.get('RELAY_SHARED_TOKEN','').strip():
        raise ValueError('네이버 API 중계 연결이 설정되지 않았습니다.')
    live=market.fetch_live_options(cfg)
    if _signature(live)!=_signature(cfg['options']): raise ValueError('최신 옵션을 먼저 불러와 상품목록을 저장하세요.')
    p=cfg['categories'][category]; current=[r for r in live if r['product']==p]
    keys={tuple(k) for k in keys}; chosen=[r for r in current if market.option_key(r) in keys]
    if not keys or len(chosen)!=len(keys) or len(chosen)==len(current): raise ValueError('삭제할 옵션을 다시 선택하세요. 마지막 옵션은 삭제 불가합니다.')
    if any(r['stock'] for r in current): raise ValueError('기존 API 안전조건: 카테고리 전체 옵션 재고를 먼저 0으로 설정하세요.')
    ids={r['id'] for r in chosen}; old=ms.snapshot(current); desired=[r for r in old if r['id'] not in ids]
    if not any(r['price']==0 for r in desired): raise ValueError('삭제 후 옵션가 0원인 상품이 최소 1개 필요합니다.')
    ms.push_structure({'product':p,'expected':old,'desired':desired})
    after=market.fetch_live_options(cfg)
    if sorted(ms.snapshot([r for r in after if r['product']==p]),key=lambda r:r['id'])!=sorted(desired,key=lambda r:r['id']):
        raise ValueError('삭제 후 재조회 결과 불일치. 판매자센터를 확인하세요.')
    return after


# Batch structural edits. Original rows are never mutated; a draft is not a
# verified Naver snapshot. All validation precedes any workbook/API write.
def _renumber(desired):
    out=[]
    for i,r in enumerate(desired,1):
        name=market.option_text(r['label'])
        if not name or any(c in name for c in '\r\n\t'):
            raise ValueError('옵션명 확인 필요')
        label=f'{i}. {name}'
        if len(label)>50: raise ValueError(f'{label}: 옵션명이 50자를 초과합니다.')
        out.append({**r,'label':label})
    if len({r['label'] for r in out})!=len(out): raise ValueError('옵션명 중복')
    return out


def _validate_desired(desired,base=None):
    if not 1<=len(desired)<=500: raise ValueError('카테고리 옵션은 1~500개여야 합니다. 마지막 옵션은 삭제할 수 없습니다.')
    if not any(r['price']==0 for r in desired): raise ValueError('옵션가 0원인 상품이 최소 1개 필요합니다. 가격책정 규칙을 확인하세요.')
    if base is not None:
        low,high=mp.option_bounds(base)
        for r in desired:
            if not low<=base+r['price']<=high: raise ValueError(f"{r['label']}: 대상 카테고리 옵션가 허용 범위를 벗어납니다.")
    for r in desired: ms.integer(r['stock'],'재고')


def batch_plan(rows,cfg,operation,entries,matcher=None,bases=None):
    """entries: additions=(category,name,stock), deletes=(product,id),
    moves=((product,id), target_category). Renumber only affected parents.
    Move is simultaneous: remove all outgoing options before resolving targets.
    """
    if _signature(rows)!=_signature(cfg['options']): raise ValueError('상품목록과 최신 옵션 정보가 다릅니다. 상품목록을 업데이트하세요.')
    if not entries: raise ValueError('변경할 상품을 입력하거나 선택하세요.')
    cats=cfg['categories']; by_key={market.option_key(r):r for r in rows}
    if len(by_key)!=len(rows): raise ValueError('중복 옵션번호')
    by_parent={p:[r for r in rows if r['product']==p] for p in cats.values()}
    if any(not rs for rs in by_parent.values()): raise ValueError('등록된 모든 카테고리의 옵션이 필요합니다.')
    old={p:ms.snapshot(rs) for p,rs in by_parent.items()}
    # Full working rows include parent/category for matching. New IDs remain None.
    work={p:[dict(r) for r in rs] for p,rs in by_parent.items()}
    affected=set(); selected=[]
    def parent(cat):
        if cat not in cats: raise ValueError('카테고리 상품번호를 먼저 저장하세요.')
        return cats[cat]
    def same_group(a,b):
        return _clean_text(a['label'])==_clean_text(b['label']) or _group(a,matcher)==_group(b,matcher)
    def select(key):
        key=tuple(str(k) for k in key)
        if key not in by_key or key in selected: raise ValueError('삭제/이동 대상이 중복되었거나 변경되었습니다. 다시 선택하세요.')
        selected.append(key); return by_key[key]
    def add_row(p,cat,name,stock,price=0,enabled=True):
        name=ms.label(market.option_text(name))
        if ',' in name: raise ValueError('한 개의 조합형 옵션값에는 쉼표를 넣을 수 없습니다.')
        return {'id':None,'label':name,'stock':ms.integer(stock,'재고 설정'),'price':price,'enabled':enabled,'product':p,'category':cat}
    if operation=='add':
        for cat,name,stock in entries:
            p=parent(cat); new=add_row(p,cat,name,stock)
            dup=next((r for rs in work.values() for r in rs if same_group(r,new)),None)
            if dup: raise ValueError(f"이미 등록된 상품입니다: {dup['category']} / {dup['label']}")
            work[p].append(new); affected.add(p)
    elif operation in ('delete','move'):
        moves=[]
        for entry in entries:
            if operation=='delete': src=select(entry)
            else:
                key,target=entry; src=select(key); dest=parent(target)
                if dest==src['product']: raise ValueError('다른 카테고리를 선택하세요.')
                moves.append((src,target,dest))
            p=src['product']; affected.add(p)
            work[p]=[r for r in work[p] if market.option_key(r)!=market.option_key(src)]
        for src,target,dest in moves:
            candidates=[r for r in work[dest] if same_group(r,src)]
            exact=[r for r in candidates if _clean_text(r['label'])==_clean_text(src['label'])]
            if candidates:
                if len(candidates)!=1 or len(exact)!=1:
                    raise ValueError(f"{src['label']}: 대상 카테고리 동일 품목의 규격/원산지를 확인하세요.")
                continue # retain destination ID, price, stock and order
            if bases is None: raise ValueError('카테고리 이동에는 수정양식의 기본 판매가가 필요합니다.')
            p=src['product']; price=bases[p]+src['price']-bases[dest]
            new=add_row(dest,target,src['label'],0,price,src['enabled'])
            work[dest].append(new); affected.add(dest)
    else: raise ValueError('지원하지 않는 작업입니다.')
    plans={}
    for p in cats.values():
        if p not in affected: continue
        desired=_renumber([{k:r[k] for k in ('id','label','stock','price','enabled')} for r in work[p]])
        _validate_desired(desired,bases[p] if bases is not None else None)
        plans[p]={'product':p,'expected':old[p],'desired':desired}
    return plans,selected


def export_batch(data,cfg,operation,entries,matcher):
    wb,ws,header,cols,rows=_open(data,cfg)
    try:
        bases={p:_base(ws,cols,rows,p) for p in cfg['categories'].values()}
        plans,selected=batch_plan(rows,cfg,operation,entries,matcher,bases)
        # Preserve the pre-existing two-stage safety policy for deletion/move.
        # A zero-preparation workbook never changes names or option IDs.
        zero_keys={k for k in selected if next(r for r in rows if market.option_key(r)==k)['stock']>0}
        keep=set()
        if zero_keys:
            for p in cfg['categories'].values():
                targets=[r for r in rows if r['product']==p and market.option_key(r) in zero_keys]
                if not targets: continue
                n=targets[0]['row']; values=market.lines(ws.cell(n,cols['옵션 재고수량']).value)
                for r in targets: values[r['index']]='0'
                ws.cell(n,cols['옵션 재고수량']).value='\n'.join(values); keep.add(n)
            step='zero'
        else:
            for p,plan in plans.items(): keep.add(_write(ws,cols,rows,p,plan['desired']))
            step=operation
        _trim(ws,header,cols,keep)
        return _bytes(wb),{'step':step,'count':len(entries),'parents':len(keep),'zero_count':len(zero_keys)}
    finally: wb.close()


def prepare_auto_batch(cfg,operation,entries,matcher):
    """Read-only preview with exact stock, price and ID snapshots."""
    if operation not in ('add','delete','move'): raise ValueError('지원하지 않는 작업입니다.')
    live=market.fetch_live_options(cfg)
    bases={}
    for r in live:
        base=ms.integer(r.get('base'),'카테고리 기본 판매가',1)
        if r['product'] in bases and bases[r['product']]!=base: raise ValueError('기본 판매가 불일치')
        bases[r['product']]=base
    if operation=='add' and any(ms.integer(e[2],'신규 재고')!=0 for e in entries):
        raise ValueError('자동 추가는 신규 재고 0개로 등록합니다. 기존 입력 재고를 0으로 변경하세요.')
    plans,selected=batch_plan(live,cfg,operation,entries,matcher,bases)
    for r in live:
        if market.option_key(r) in selected and r['stock']!=0:
            raise ValueError(f"{r['label']}: 삭제/이동할 옵션만 재고를 0으로 설정한 뒤 다시 조회하세요. 다른 옵션은 변경할 필요 없습니다.")
    for p,plan in plans.items():
        plan['base']=bases[p]
        check=ms.push_structure(plan,dry_run=True)
        if check.get('dry_run') is not True: raise ValueError('미리보기 전용 중계 응답 확인 실패')
    return plans


def apply_auto_batch(cfg,operation,entries,matcher,preview):
    """Revalidate confirmed preview before writes; never automatically retry."""
    plans=prepare_auto_batch(cfg,operation,entries,matcher)
    if plans!=preview: raise ValueError('미리보기 이후 옵션/재고/가격 변경됨. 다시 미리보기를 실행하세요.')
    def verify(current,p,desired):
        actual=ms.snapshot([r for r in current if r['product']==p]); by_label={r['label']:r for r in actual}
        if len(actual)!=len(desired) or len(by_label)!=len(actual): raise ValueError('구성 변경 후 옵션 수 불일치')
        for r in desired:
            found=by_label.get(r['label'])
            if not found or any(found[k]!=r[k] for k in ('price','enabled','stock')) or (r['id'] is not None and found['id']!=r['id']):
                raise ValueError('옵션 구성/고유번호/재고 재조회 불일치')
    completed=[]
    for p,plan in plans.items():
        try:
            result=ms.push_structure(plan)
            verify(result['options'],p,plan['desired'])
            completed.append(p)
        except Exception as e:
            raise RuntimeError(f'완료 상품번호 {completed}, 현재 상품번호 {p} 반영 여부 확인 필요: {e}') from e
    live=market.fetch_live_options(cfg)
    for p,plan in plans.items(): verify(live,p,plan['desired'])
    return live
