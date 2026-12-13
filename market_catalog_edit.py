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
