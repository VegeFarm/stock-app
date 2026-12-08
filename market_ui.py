"""Streamlit pages for the independent thousand-won market menu."""
import io
import json
import os
from pathlib import Path
import pandas as pd
import streamlit as st
from openpyxl import load_workbook
import market


def _stock_names():
    from config import APP_DATA_DIR
    p=Path(os.environ.get('STOCKAPP_DATA_DIR') or str(APP_DATA_DIR/'stock_bulk'))/'stock_config.json'
    if not p.exists(): return []
    return [str(r['name']) for r in json.loads(p.read_text(encoding='utf-8')).get('products',[]) if r.get('name')]


def _save(cfg):
    market.save_config(cfg)
    st.success('저장 완료')
    st.rerun()


MARKET_PAGES = [
    ('📄 주문 출력', '주문 출력'),
    ('📦 재고관리', '재고관리'),
    ('⚙️ 재고 배분 규칙', '재고 배분 규칙'),
    ('⚖️ 중량 환산규칙', '중량 환산규칙'),
    ('🔗 카테고리 연동', '카테고리 연동'),
    ('📁 설정 백업/복원', '설정 백업/복원'),
]


def render_market_navigation():
    # Only shown inside the market page, like bulk stock's internal menu.
    names = [name for _, name in MARKET_PAGES]
    current = st.session_state.get('market_page', '주문 출력')
    if current not in names:
        current = '주문 출력'
    numbers = '①②③④⑤⑥'
    st.sidebar.title('메뉴')
    with st.sidebar.expander('📂 펼쳐보기', expanded=False):
        selected = st.radio(
            '이동', names, index=names.index(current),
            format_func=lambda name: f'{numbers[names.index(name)]} {name}',
            key='market_nav_radio',
        )
    st.session_state['market_page'] = selected
    return selected


def render_market_page(app):
    page = render_market_navigation()
    st.title('🛒 천원의 장보기')
    if page != '주문 출력':
        st.subheader(page)
    if page=='주문 출력':
        render_outputs(app); return
    try:
        cfg=market.load_config()
        if page=='카테고리 연동': render_categories(cfg,app)
        elif page=='재고 배분 규칙': render_ratios(cfg)
        elif page=='중량 환산규칙': render_weights(cfg,app)
        elif page=='재고관리': render_stock(cfg)
        else: render_backup(cfg)
    except Exception as e:
        st.error(str(e))


def render_outputs(a):
    st.caption('제품별 집계 + 수취인별 PDF + 스티커용지 PDF + 컬리주문_등록양식 자동작성')
    st.markdown('---')
    base=st.session_state.get('market_base')
    summary=st.session_state.get('market_summary')
    if base is None or summary is None:
        st.info('기존 엑셀 업로드 메뉴에서 주문 엑셀을 먼저 업로드하세요. 다시 업로드할 필요는 없습니다.')
        return
    st.caption('연동 주문 엑셀: '+st.session_state.get('orders_source_name',''))
    if base.empty or summary.empty:
        st.info('천원의 장보기 주문이 없습니다.')
        return
    st.caption(f'천원의 장보기 상품주문 행: {len(base)}건 · 배송유형: 자동')
    with st.expander('✅ 결과 (제품명 / 구분 / 수량)',expanded=False):
        st.dataframe(summary,use_container_width=True,height=520)
    with st.expander('⚠️ 미매칭/누락 행 (규칙 추가용)',expanded=False):
        bad=st.session_state.get('market_order_issues')
        if bad is not None:
            st.dataframe(bad.head(300),use_container_width=True)
    st.download_button('⬇️ 제품별 개수 PDF 다운로드',a['build_summary_pdf'](summary),'천원의장보기_제품별개수.pdf','application/pdf',use_container_width=True)

    st.markdown('---')
    st.subheader('🏷️ 스티커용지 PDF')
    # Keep the existing common exclusion list; no separate rule storage.
    saved=list(a['load_sticker_exclude']() or [])
    products=sorted({str(p).strip() for p in summary['제품명'].dropna() if str(p).strip()})
    # Separate widget keys prevent clashes with the normal order page.
    k='market_sticker_exclude_editor'; k_extra='market_sticker_exclude_extra'
    if k not in st.session_state:
        st.session_state[k]=[p for p in saved if p in products]
    else:
        st.session_state[k]=[p for p in st.session_state[k] if p in products]
    if k_extra not in st.session_state:
        st.session_state[k_extra]=','.join(p for p in saved if p not in products)
    with st.expander('🚫 스티커로 출력하지 않을 상품 설정',expanded=False):
        st.caption('기존 일반상품 화면과 동일한 제외목록을 사용합니다. 저장하면 양쪽에 적용됩니다.')
        st.multiselect('제외할 상품 (현재 주문에 존재하는 상품)',products,key=k)
        st.text_input('추가 제외 (옵션에 없는 상품 · 쉼표로 여러개 입력 · 정확히 일치)',key=k_extra,placeholder='예: 고수,딜')
        if st.button('💾 제외목록 저장',key='market_sticker_exclude_save',use_container_width=True):
            extra=[a['normalize_text'](p) for p in (st.session_state.get(k_extra) or '').split(',') if a['normalize_text'](p)]
            saved=list(dict.fromkeys(list(st.session_state.get(k) or [])+extra))
            a['save_sticker_exclude'](saved)
            st.session_state['sticker_exclude_products']=saved
            for key in ('sticker_exclude_products_editor','sticker_exclude_products_extra'):
                st.session_state.pop(key,None)
            st.success('저장되었습니다. 일반상품에도 동일하게 적용됩니다.')
        st.write('현재 저장된 값:',', '.join(saved) or '없음')
    excluded=set(saved); excluded_count=0; stickers=[]
    for _,r in summary.iterrows():
        name=str(r['제품명']).strip(); spec=str(r['구분']).strip(); qty=a['_as_int_qty'](r['수량'])
        if qty<=0: continue
        if name in excluded:
            excluded_count+=qty
        else:
            stickers.extend([name+(spec if spec not in ('','-','nan','None') else '')]*qty)
    st.caption(f"총 {len(stickers)}개 · 페이지당 65칸 · 글자 {a['STICKER_FONT_SIZE']}pt · 용지 21×29.5cm · 여백 L/R0.4 T1.1 B1.0cm · 라벨 3.82×2.11cm · 가로간격 0.3cm(자동보정) (제외 {excluded_count}개)")
    if stickers:
        st.download_button('⬇️ 스티커용지 PDF 다운로드',a['build_sticker_pdf'](sorted(stickers)),'천원의장보기_스티커용지.pdf','application/pdf',use_container_width=True)
    else:
        st.info('출력할 스티커가 없습니다.')

    st.markdown('---')
    st.subheader('📄 수취인별 출력 ( 자동 )')
    entries=[]; tc_rows=[]
    for _,g in base.groupby(['구매자명','수취인명','통합배송지'],sort=False,dropna=False):
        group_summary=a['order_summary'](g,st.session_state.get('market_bundle_units',[]),st.session_state.get('excel_default_unit','개'))
        items=', '.join(f"{r['제품명']}/{r['구분'] or '-'} {a['fmt_qty'](r['수량'])}" for _,r in group_summary.iterrows())
        r=g.iloc[0]; recv=str(r['수취인명']).strip(); entries.append({'수취인명':recv,'items_line':items,'그룹배송구분':'자동'})
        def first(col):
            for v in g[col]:
                if pd.notna(v) and str(v).strip(): return str(v).strip()
            return ''
        tc_rows.append({'판매처주문번호':'','배송예정일':st.session_state['market_req_day'],'주문자':a['_limit_tc_name_20'](r['구매자명']),'수령자':a['_limit_tc_name_20'](recv),'수령자도로명주소':first('통합배송지'),'수령자연락처':first('수취인연락처'),'출입방법상세설명':a['_clean_access_message'](first('배송메세지')),'상품명':market.MARKET_LABEL,'배송유형':'자동','그룹배송구분':'자동'})
    st.write(f'자동배송: {len(entries)}명')
    st.download_button('⬇️ 수취인별 PDF 다운로드',a['build_recipient_pdf'](entries,footer_prefix='천원의 장보기'),'천원의장보기_수취인별.pdf','application/pdf',use_container_width=True)

    st.markdown('---')
    st.subheader('🧾 컬리주문_등록양식 ( 자동 )')
    template=a['TC_TEMPLATE_DEFAULT_PATH']
    if template.exists():
        st.write(f'자동배송 행: {len(tc_rows)} (배송유형: 자동)')
        st.download_button('⬇️ 컬리주문_등록양식(자동) 엑셀 다운로드',a['build_tc_excel_bytes'](template.read_bytes(),tc_rows),'천원의장보기_송장.xlsx','application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',use_container_width=True)
    else:
        st.error('기존 컬리주문_등록양식.xlsx 파일을 확인하세요.')


def render_categories(cfg,a):
    st.caption('각 카테고리의 스마트스토어 채널 상품번호를 등록합니다. 옵션 순번과 ID를 읽어 자동 연결합니다.')
    with st.form('market_categories_form'):
        vals={c:st.text_input(c,value=cfg['categories'].get(c,'')) for c in market.CATEGORIES}
        if st.form_submit_button('상품번호 저장'):
            new={k:v.strip() for k,v in vals.items() if v.strip()}
            cfg['options']=[o for o in cfg['options'] if new.get(o['category'])==o['product']]
            cfg['categories']=new; _save(cfg)
    if st.button('네이버 API 옵션정보 불러오기'):
        cfg['options']=market.fetch_live_options(cfg); _save(cfg)
    st.caption('중계서버 연결 전에는 스마트스토어 수정양식 엑셀로 옵션정보를 등록할 수 있습니다.')
    f=st.file_uploader('스마트스토어 상품 수정양식',type=['xlsx'],key='market_catalog_upload')
    if f and st.button('엑셀에서 옵션정보 불러오기'):
        wb=load_workbook(io.BytesIO(f.getvalue())); ws=wb.active
        try:
            header=next(r for r in range(1,min(ws.max_row,15)+1) if '옵션번호' in [c.value for c in ws[r]] and '상품번호' in [c.value for c in ws[r]])
            if not cfg['categories']: raise ValueError('상품번호를 먼저 저장하세요.')
            rows,_=market.excel_options(ws,header,cfg); cfg['options']=rows; _save(cfg)
        finally: wb.close()
    if cfg['options']:
        matcher=a['build_mapping_matcher'](a['load_mapping_rules']())
        rows=[]
        for o in cfg['options']:
            p,ok,_=matcher(market.option_text(o['label']))
            rows.append({'카테고리':o['category'],'옵션명':o['label'],'연결 상품':p if ok else '⚠️ 미매칭','사용':'Y' if o['enabled'] else 'N','옵션번호':o['id']})
        st.dataframe(pd.DataFrame(rows),hide_index=True,use_container_width=True)


def render_ratios(cfg):
    st.caption('직접 등록한 상품만 배분합니다. 미등록 상품은 기존 MAP/MUL 그대로, 장보기 재고 변경 없음. 여분 0, 중복 카테고리 균등 배분.')
    names=sorted(set(_stock_names())-set(cfg['ratios']))
    if names:
        with st.form('market_ratio_add'):
            name=st.selectbox('재고 산출 규칙 상품',names)
            ratio=st.number_input('일반상품 (%)',0,100,80)
            if st.form_submit_button('상품 추가'):
                cfg['ratios'][name]=ratio; _save(cfg)
    elif not cfg['ratios']: st.info('기존 재고일괄변경 메뉴에서 상품목록을 먼저 저장하세요.')
    if cfg['ratios']:
        df=pd.DataFrame([{'상품명':n,'일반상품(%)':v,'장보기(%)':100-v,'삭제':False} for n,v in cfg['ratios'].items()])
        edited=st.data_editor(df,hide_index=True,disabled=['상품명','장보기(%)'],column_config={'일반상품(%)':st.column_config.NumberColumn(min_value=0,max_value=100,step=1),'삭제':st.column_config.CheckboxColumn()},key='market_ratio_edit',use_container_width=True)
        if st.button('배분 비율 저장'):
            cfg['ratios']={r['상품명']:r['일반상품(%)'] for _,r in edited.iterrows() if not r['삭제']}; _save(cfg)


def render_weights(cfg,a):
    st.caption('천원의 장보기 전용. 판매 단위는 그대로 출력하고 제품별 합계와 재고 배분에서만 환산합니다.')
    names=sorted({r['display_name'] for r in a['load_mapping_rules']() if r.get('enabled',True) and r.get('display_name')}-set(cfg['weights']))
    if names:
        with st.form('market_weight_add'):
            name=st.selectbox('표시 상품명',names)
            unit=st.selectbox('1단위',['통','개','팩','봉','단','박스'])
            grams=st.number_input('단위당 중량(g)',min_value=0.01,value=100.0)
            if st.form_submit_button('환산규칙 추가'):
                cfg['weights'][name]={'unit':unit,'grams':grams}; _save(cfg)
    if cfg['weights']:
        df=pd.DataFrame([{'상품명':n,'단위':v['unit'],'중량(g)':v['grams'],'삭제':False} for n,v in cfg['weights'].items()])
        edited=st.data_editor(df,hide_index=True,disabled=['상품명'],column_config={'단위':st.column_config.SelectboxColumn(options=['통','개','팩','봉','단','박스']),'중량(g)':st.column_config.NumberColumn(min_value=0.01),'삭제':st.column_config.CheckboxColumn()},key='market_weight_edit',use_container_width=True)
        if st.button('중량 환산규칙 저장'):
            cfg['weights']={r['상품명']:{'unit':r['단위'],'grams':r['중량(g)']} for _,r in edited.iterrows() if not r['삭제']}; _save(cfg)


def render_stock(cfg):
    st.caption('카테고리별 옵션 재고를 수정합니다. 직접 수정은 일반상품에 영향을 주지 않습니다. 실제 보유량 확인 후 반영하세요.')
    if not cfg['categories']:
        st.info('카테고리 연동 메뉴에서 상품번호를 먼저 등록하고 저장해 주세요.')
        return
    mode=st.radio('재고 수정 방식',['네이버 API','엑셀 수정양식'],horizontal=True,key='market_stock_mode')
    if mode=='네이버 API':
        if st.button('현재 재고 불러오기'):
            st.session_state['market_live_stock']=market.fetch_live_options(cfg)
            st.session_state['market_stock_revision']=st.session_state.get('market_stock_revision',0)+1
        rows=st.session_state.get('market_live_stock',[])
        if not rows: return
        if {r['product'] for r in rows}!=set(cfg['categories'].values()): st.warning('카테고리 변경됨. 다시 조회하세요.'); return
        f=None
    else:
        f=st.file_uploader('스마트스토어 수정양식',type=['xlsx'],key='market_stock_xlsx')
        if not f: return
        wb=load_workbook(io.BytesIO(f.getvalue())); ws=wb.active
        try:
            header=next(r for r in range(1,min(ws.max_row,15)+1) if '옵션번호' in [c.value for c in ws[r]] and '상품번호' in [c.value for c in ws[r]])
            rows,_=market.excel_options(ws,header,cfg)
        finally: wb.close()
    df=pd.DataFrame([{'카테고리':r['category'],'상품번호':r['product'],'옵션번호':r['id'],'옵션명':r['label'],'현재 재고':r['stock'],'변경 재고':r['stock']} for r in rows])
    if df.empty:
        st.warning('등록된 상품번호와 일치하는 옵션이 없습니다. 상품번호와 엑셀을 확인해 주세요.')
        return
    edited=st.data_editor(df,hide_index=True,disabled=[c for c in df.columns if c!='변경 재고'],column_config={'변경 재고':st.column_config.NumberColumn(min_value=0,step=1,required=True)},key=f"market_stock_editor_{mode}_{st.session_state.get('market_stock_revision',0)}",use_container_width=True)
    absolute={}
    for _,r in edited.iterrows():
        n=r['변경 재고']
        if pd.isna(n) or float(n)!=int(n) or int(n)<0: raise ValueError('변경 재고는 0 이상의 정수여야 합니다.')
        if int(n)!=r['현재 재고']: absolute[(r['상품번호'],r['옵션번호'])]=int(n)
    if mode=='네이버 API':
        if st.button('변경 재고 적용',disabled=not absolute):
            try:
                result=market.push_live_options(rows,absolute=absolute)
                st.success(f"변경 옵션 {result.get('sent',0)}개")
            finally: st.session_state.pop('market_live_stock',None)
    elif absolute:
        # Only export changed parent rows; preserve every other option field.
        wb=load_workbook(io.BytesIO(f.getvalue())); ws=wb.active
        try:
            inc={(r['product'],r['id']):absolute[(r['product'],r['id'])]-r['stock'] for r in rows if (r['product'],r['id']) in absolute}
            changed=market.apply_excel_option_deltas(ws,rows,inc); keep={r['행번호'] for r in changed}
            for r in range(ws.max_row,header,-1):
                if r not in keep: ws.delete_rows(r)
            out=io.BytesIO(); wb.save(out)
            st.download_button('장보기 재고 수정양식 다운로드',out.getvalue(),'천원의장보기_재고수정.xlsx','application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        finally: wb.close()


def render_backup(cfg):
    st.caption('Render 영구 저장소의 장보기 설정만 백업합니다. 기존 설정은 건드리지 않습니다.')
    st.download_button('장보기 설정 백업',json.dumps(cfg,ensure_ascii=False,indent=2).encode(),'market_v1.json','application/json')
    f=st.file_uploader('장보기 설정 복원',type=['json'],key='market_backup_upload')
    if f and st.button('복원 적용'):
        _save(market.validate_config(json.loads(f.getvalue().decode('utf-8'))))
