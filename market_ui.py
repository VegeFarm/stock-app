"""Streamlit pages for the independent thousand-won market menu."""
import io
import json
import os
from pathlib import Path
import pandas as pd
import streamlit as st
from openpyxl import load_workbook
import market
import market_sales


def _stock_config():
    from config import APP_DATA_DIR
    root=Path(os.environ.get('STOCKAPP_DATA_DIR') or str(APP_DATA_DIR/'stock_bulk'))
    for name in ('stock_config.json','stock_config.bak.json'):
        p=root/name
        if not p.exists(): continue
        try:
            data=json.loads(p.read_text(encoding='utf-8'))
            if isinstance(data,dict): return data
        except (ValueError,OSError): continue
    return {'products':[],'rules':{}}


def _catalog(cfg,a):
    matcher=a['build_mapping_matcher'](a['load_mapping_rules']())
    return market.catalog_items(cfg,matcher),matcher


def _group_label(rows):
    return rows[0]['display'] if rows[0]['matched'] else rows[0]['name']+' (미매칭)'


def _catalog_select(items,key):
    groups=market.catalog_groups(items)
    if not groups:
        st.info('상품목록 관리에서 옵션정보를 먼저 불러오세요.')
        return None,[]
    keys=sorted(groups,key=lambda k:_group_label(groups[k]))
    if st.session_state.get(key) not in keys: st.session_state.pop(key,None)
    def label(k):
        rows=groups[k]; name=_group_label(rows)
        aliases=list(dict.fromkeys(r['name'] for r in rows if r['name']!=rows[0]['display'])) if rows[0]['matched'] else []
        return name+(' (원본: '+', '.join(aliases)+')' if aliases else '')
    chosen=st.selectbox('상품명 검색',keys,index=None,
                        placeholder='상품명 검색 또는 선택',format_func=label,key=key)
    return chosen,groups.get(chosen,[])


def _show_catalog_history(cfg,issues):
    history=cfg['catalog_history']; recent=history[-1] if history else None
    events=recent['events'] if recent and st.session_state.get('market_recent_notice')==recent.get('at') else []
    # Scope styling to these two expander headers, not the sidebar or the whole app.
    css=[]
    for key,active,bg,fg in [('market_recent_changes',bool(events),'#fff0ce','#704900'),('market_rule_alert',bool(issues),'#ffe5e5','#8f2424')]:
        if active:
            css.append(f'.st-key-{key} [data-testid="stExpander"] details > summary {{background-color:{bg} !important;color:{fg} !important;}} .st-key-{key} [data-testid="stExpander"] details > summary p {{color:{fg} !important;}}')
    if css: st.markdown('<style>'+''.join(css)+'</style>',unsafe_allow_html=True)
    def stamp(h): return str(h.get('at','')).replace('T',' ').replace('+09:00',' (KST)')
    def event_table(ev):
        st.dataframe(pd.DataFrame([{'구분':e.get('type',''),'상품명':e.get('name',''),'변경 전':e.get('before',''),'변경 후':e.get('after',''),'상세':e.get('detail','')} for e in ev]),hide_index=True,use_container_width=True)
    with st.container(key='market_recent_changes'):
        with st.expander(f'📋 최근 상품목록 변경사항 ({len(events)}건)',expanded=False):
            if recent and st.session_state.get('market_recent_notice')==recent.get('at'):
                st.caption(stamp(recent)+' · '+recent.get('source',''))
                if recent.get('initial'): st.caption('최초 등록 — 비교할 이전 목록 없음')
                elif not events: st.caption('직전 업데이트와 비교하여 변경사항이 없습니다.')
                else:
                    counts=pd.Series([e['type'] for e in events]).value_counts(sort=False)
                    st.caption(' · '.join(f'{k} {v}건' for k,v in counts.items()))
                    event_table(events)
            else: st.caption('이번 접속에서 새 변경사항이 없습니다. 이전 기록은 최근 업데이트 기록에서 확인하세요.')
    with st.container(key='market_rule_alert'):
        with st.expander(f'⚠️ 기존 재고 규칙 확인 필요 ({len(issues)}건)',expanded=False):
            if issues:
                st.dataframe(pd.DataFrame([{k:v for k,v in r.items() if k not in ('kind','key')} for r in issues]),hide_index=True,use_container_width=True)
                st.caption('해당 규칙 메뉴에서 판매 규격과 연결을 확인하고 다시 저장하거나, 필요 없어진 규칙을 직접 삭제하세요. 영향을 받은 배분은 확인 전 건너뜁니다. 기존 규칙은 자동으로 변경하지 않습니다.')
            else: st.caption('현재 저장 목록 기준으로 확인할 규칙이 없습니다.')
    with st.expander(f'🕒 최근 업데이트 기록 ({len(history)}/5회)',expanded=False):
        if not history: st.caption('업데이트 기록 없음')
        for h in reversed(history):
            st.markdown('**'+stamp(h)+' · '+h.get('source','')+'**')
            ev=h['events']
            if ev: event_table(ev)
            else: st.caption('최초 등록' if h.get('initial') else '변경사항 없음')


def _save(cfg,catalog=False,notice=False):
    market.save_config(cfg)
    if notice:
        st.session_state['market_recent_notice']=cfg.get('catalog_updated_at','')
    if catalog:
        st.session_state.pop('market_live_stock',None)
        st.session_state['market_stock_revision']=st.session_state.get('market_stock_revision',0)+1
    st.success('저장 완료')
    st.rerun()


MARKET_PAGES = [
    ('📄 주문 출력', '주문 출력'),
    ('📦 판매상품 관리', '판매상품 관리'),
    ('⚙️ 재고 배분 규칙', '재고 배분 규칙'),
    ('⚖️ 단위 환산규칙', '단위 환산규칙'),
    ('💰 가격책정 규칙', '가격책정 규칙'),
    ('📋 상품목록 관리', '상품목록 관리'),
    ('📁 설정 백업/복원', '설정 백업/복원'),
]


def render_market_navigation():
    # Only shown inside the market page, like bulk stock's internal menu.
    names = [name for _, name in MARKET_PAGES]
    current = st.session_state.get('market_page', '주문 출력')
    if current == '재고관리':
        current = '판매상품 관리'
    if current == '중량 환산규칙':
        current = '단위 환산규칙'
    if current == '카테고리 연동':
        current = '상품목록 관리'
    if st.session_state.get('market_nav_radio') not in names:
        st.session_state.pop('market_nav_radio', None)
    if current not in names:
        current = '주문 출력'
    numbers = '①②③④⑤⑥⑦'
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
        if page in ('상품목록 관리','재고 배분 규칙','단위 환산규칙'):
            items,matcher=_catalog(cfg,app)
            baseline=market.catalog_items({'options':cfg['catalog_snapshot']},matcher) if cfg['catalog_snapshot'] else items
            if market.seed_rule_refs(cfg,baseline,_stock_config(),matcher): market.save_config(cfg)
        if page=='상품목록 관리': render_categories(cfg,app)
        elif page=='재고 배분 규칙': render_ratios(cfg,app)
        elif page=='단위 환산규칙': render_weights(cfg,app)
        elif page=='판매상품 관리': render_stock(cfg,app)
        elif page=='가격책정 규칙': render_pricing(cfg,app)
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
    st.caption('상품번호와 옵션정보를 최초 한 번 저장합니다. 상품 구성이 바뀌었을 때만 다시 불러오세요.')
    with st.expander('카테고리 연동 설정',expanded=False):
        with st.form('market_categories_form'):
            vals={c:st.text_input(c,value=cfg['categories'].get(c,'')) for c in market.CATEGORIES}
            if st.form_submit_button('상품번호 저장'):
                new={k:v.strip() for k,v in vals.items() if v.strip()}
                if new != cfg['categories']:
                    # Last complete snapshot stays intact for the next successful comparison.
                    cfg['options']=[o for o in cfg['options'] if new.get(o['category'])==o['product']]
                    cfg['categories']=new
                _save(cfg,catalog=True)
    items,matcher=_catalog(cfg,a)
    stock_cfg=_stock_config()
    left,right=st.columns(2)
    with left:
        st.markdown('#### 자동 가져오기')
        st.caption('네이버 API를 이용한 옵션 조회')
        if st.button('네이버 API 옵션정보 불러오기',use_container_width=True):
            try:
                _save(market.replace_catalog(cfg,market.fetch_live_options(cfg),'자동',matcher,stock_cfg),catalog=True,notice=True)
            except Exception as e:
                st.error(f'옵션 조회 실패 — 기존 저장 목록 유지: {e}')
    with right:
        st.markdown('#### 수동 가져오기')
        st.caption('스마트스토어 상품 수정양식')
        f=st.file_uploader('엑셀 파일 업로드',type=['xlsx'],key='market_catalog_upload')
        if st.button('엑셀에서 옵션정보 불러오기',disabled=f is None,use_container_width=True):
            try:
                wb=load_workbook(io.BytesIO(f.getvalue()),read_only=False); ws=wb.active
                try:
                    header=next((r for r in range(1,min(ws.max_row,15)+1) if '옵션번호' in [c.value for c in ws[r]] and '상품번호' in [c.value for c in ws[r]]),None)
                    if header is None: raise ValueError('상품번호/옵션번호 열을 찾을 수 없습니다.')
                    if not cfg['categories']: raise ValueError('상품번호를 먼저 저장하세요.')
                    rows,_=market.excel_options(ws,header,cfg)
                    new=market.replace_catalog(cfg,rows,'수동',matcher,stock_cfg)
                finally: wb.close()
                _save(new,catalog=True,notice=True)
            except Exception as e:
                st.error(f'엑셀 불러오기 실패 — 기존 저장 목록 유지: {e}')
    _show_catalog_history(cfg,market.rule_issues(cfg,items,stock_cfg,matcher))
    st.markdown('---')
    st.markdown('#### 저장된 상품목록')
    groups=market.catalog_groups(items)
    duplicates={k:v for k,v in groups.items() if any(r['duplicate'] for r in v)}
    cols=st.columns(3)
    for col,title,n in zip(cols,['실제 품목','전체 옵션','중복 상품'],[len(groups),len(items),len(duplicates)]):
        col.metric(title,f'{n}'+('개' if title=='전체 옵션' else '종'))
    st.caption('마지막 업데이트: '+(cfg.get('catalog_updated_at','').replace('T',' ').replace('+09:00',' (KST)') or '기록 없음 / 옵션정보 다시 불러오기 필요'))
    st.caption('★ 중복 등록 상품 · 미사용 옵션도 목록에 표시합니다.')
    if not items: st.info('저장된 상품목록이 없습니다. 옵션정보를 불러오세요.')
    missing=set(cfg['categories'].values())-{o['product'] for o in items}
    if missing: st.warning('새로 연결하거나 변경된 카테고리의 옵션정보를 다시 불러오세요.')
    for c,col in zip(market.CATEGORIES,st.columns(3)):
        rows=[r for r in items if r['category']==c]
        with col:
            st.markdown(f'**{c}** ({len(rows)}개)')
            if rows:
                table=[{'상품명':('★ ' if r['duplicate'] else '')+(r['display'] if r['matched'] else r['name']),
                        '규격':r['spec']} for r in rows]
                # Status remains in stored options, but not in the visible catalog.
                df=pd.DataFrame(table)
                st.dataframe(df,hide_index=True,use_container_width=True,height=min(850,38+35*len(rows)))
            else: st.caption('저장된 옵션 없음')
    with st.expander(f'중복 등록 상품 ({len(duplicates)}종)',expanded=False):
        if duplicates:
            rows=[]
            for group in duplicates.values():
                categories=[c for c in market.CATEGORIES if any(r['category']==c for r in group)]
                rows.append({'상품명':'★ '+_group_label(group),'등록 카테고리':' / '.join(categories)})
            st.dataframe(pd.DataFrame(rows),hide_index=True,use_container_width=True)
        else: st.caption('중복 등록 상품 없음')
    if any(not r['matched'] for r in items):
        st.caption('미매칭 상품은 기존 상품명 매칭 규칙을 확인하세요. 규칙 편집/재고 배분은 연결된 상품만 가능합니다.')
    st.caption('저장된 상품목록을 사용합니다. 표시된 목록은 실시간 재고가 아닙니다.')


def render_ratios(cfg,a):
    st.caption('직접 등록한 상품만 배분합니다. 미등록 상품은 기존 MAP/MUL 그대로, 장보기 재고 변경 없음. 여분 0, 중복 카테고리 균등 배분.')
    items,matcher=_catalog(cfg,a)
    stock_cfg=_stock_config()
    chosen,rows=_catalog_select(items,'market_ratio_catalog_select')
    issues={r['key']:r['확인 내용'] for r in market.rule_issues(cfg,items,stock_cfg,matcher) if r['kind']=='ratios'}
    connected={}
    for k,group in market.catalog_groups(items).items():
        if group[0]['matched']:
            base,_=market.resolve_stock_base(group[0]['display'],stock_cfg,matcher)
            if base: connected[base]=k
    if rows:
        st.caption('연결 카테고리: '+' / '.join(dict.fromkeys(r['category'] for r in rows)))
        base,error=market.resolve_stock_base(rows[0]['display'],stock_cfg,matcher) if rows[0]['matched'] else (None,'기존 상품명 매칭 규칙 미연결')
        if not any(r['enabled'] for r in rows): error='사용 중인 장보기 옵션 없음'; base=None
        if not base:
            st.warning(error+' — 재고일괄변경의 기준 상품 및 상품명 매칭 규칙을 확인하세요.')
        else:
            st.caption(f'재고 산출 기준 상품: {base} · '+('규칙 등록됨' if base in cfg['ratios'] else '규칙 미등록'))
            if base in issues: st.warning(issues[base]+' — 확인 후 배분 비율을 다시 저장하세요.')
            ratio=st.number_input('일반상품 (%)',0.0,100.0,float(cfg['ratios'].get(base,80)),step=1.0,key=f'market_ratio_value_{base}')
            st.write(f'천원의 장보기: {100-ratio:g}%')
            c1,c2=st.columns(2)
            if c1.button('배분 비율 저장',key=f'market_ratio_save_{base}'):
                cfg['ratios'][base]=ratio; market.remember_rule(cfg,'ratios',base,rows); _save(cfg)
            if c2.button('선택 상품 규칙 삭제',disabled=base not in cfg['ratios'],key=f'market_ratio_delete_{base}'):
                cfg['ratios'].pop(base,None); market.remember_rule(cfg,'ratios',base,None); _save(cfg)
    st.markdown('---')
    st.markdown('#### 등록된 재고 배분 규칙')
    if cfg['ratios']:
        st.dataframe(pd.DataFrame([{'상품명':_group_label(market.catalog_groups(items)[connected[n]]) if n in connected else n,'일반상품(%)':v,'장보기(%)':100-v,'상태':issues.get(n,'연결됨' if n in connected else '연결 확인 필요')} for n,v in cfg['ratios'].items()]),hide_index=True,use_container_width=True)
        orphan=[n for n in cfg['ratios'] if n not in connected]
        if orphan:
            st.warning('현재 상품목록과 연결되지 않는 기존 규칙은 자동 삭제하지 않습니다.')
            with st.expander('연결 확인 필요 규칙 삭제',expanded=False):
                n=st.selectbox('삭제할 기존 규칙',orphan,key='market_ratio_orphan')
                if st.button('선택 규칙 삭제',key='market_ratio_orphan_delete'):
                    cfg['ratios'].pop(n,None); market.remember_rule(cfg,'ratios',n,None); _save(cfg)
    else: st.caption('등록된 배분 규칙 없음')


def _render_unit_comparison(cfg,a,items,matcher,stock_cfg):
    mapping_rules=a['load_mapping_rules']()
    expressions=a['parse_rules'](a['load_rules_text']())
    comparison=market.cached_sale_unit_comparison(cfg,stock_cfg,mapping_rules,matcher,expressions)
    def covered(r):
        w=cfg['weights'].get(r['name'])
        return bool(w and {w['unit'],market.weight_target(w)}=={r['unit'],r['target']})
    needed=[r for r in comparison if r['status']=='needed' and not covered(r)]
    unknown=[r for r in comparison if r['status']=='unknown']
    st.markdown('#### ⚠️ 단위 환산규칙 설정 필요')
    st.caption('재고 배분규칙을 등록한 상품만 일반상품 MAP/MUL 규격과 장보기 규격을 비교합니다. 제품별 합계 표현 규칙(PACK/BOX/EA)의 환산값은 추천값으로만 표시하며 직접 확인 후 저장합니다.')
    if needed:
        import hashlib,math
        revision=hashlib.sha256(json.dumps(needed,ensure_ascii=False,sort_keys=True).encode()).hexdigest()[:16]
        with st.form('market_weight_bulk_form_'+revision):
            data=pd.DataFrame([{'상품명':r['name'],'일반상품 규격':', '.join(r['normal_specs']),
                '장보기 규격':', '.join(r['market_specs']),'기준 단위':'1'+r['unit'],'환산 단위':r['target'],
                '표현 규칙 참고':r['hint'],'추천값':r['suggested'],'환산 수량':None} for r in needed])
            data['환산 수량']=pd.to_numeric(data['환산 수량'],errors='coerce')
            edited=st.data_editor(data,hide_index=True,use_container_width=True,
                disabled=[c for c in data.columns if c!='환산 수량'],
                column_config={'환산 수량':st.column_config.NumberColumn(min_value=0.000001,format='%.6f')},
                key='market_weight_bulk_editor_'+revision)
            submitted=st.form_submit_button('💾 환산규칙 저장',use_container_width=True)
        if submitted:
            updates={}
            for idx,r in enumerate(needed):
                v=edited.iloc[idx]['환산 수량']
                if pd.isna(v): continue
                v=float(v)
                if not math.isfinite(v) or v<=0:
                    st.error('환산 수량은 0보다 큰 숫자여야 합니다.'); return comparison
                updates[r['name']]={'unit':r['unit'],'target':r['target'],'factor':v,'summary_unit':r['normal_unit']}
            if not updates: st.info('입력한 환산 수량이 없습니다.')
            else:
                groups=market.catalog_groups(items)
                for name,value in updates.items():
                    cfg['weights'][name]=value
                    market.remember_rule(cfg,'weights',name,groups[('mapped',name)])
                _save(cfg)
    else: st.info('자동 확인된 미설정 환산규칙이 없습니다.')
    if unknown:
        with st.expander(f'⚠️ 재고 배분 대상 — 규격 확인 필요 ({len(unknown)}종)',expanded=False):
            st.caption('실제 판매 규격 확인 후 직접 설정하세요.')
            st.dataframe(pd.DataFrame([{'상품명':r['name'],'일반상품 규격':', '.join(r['normal_specs']) or '확인 필요',
                '장보기 규격':', '.join(r['market_specs']),'확인 내용':r['reason'],'표현 규칙 참고':r['hint']} for r in unknown]),hide_index=True,use_container_width=True)
    st.markdown('---')
    return comparison


def render_weights(cfg,a):
    st.caption('천원의 장보기 전용. 포장 출력은 기존 판매 단위 그대로, 합계와 배분에서만 양방향 환산합니다. 한 상품당 1개 단위 관계를 설정할 수 있습니다.')
    items,matcher=_catalog(cfg,a)
    stock_cfg=_stock_config()
    issues={r['key']:r['확인 내용'] for r in market.rule_issues(cfg,items,stock_cfg,matcher) if r['kind']=='weights'}
    comparison={r['name']:r for r in _render_unit_comparison(cfg,a,items,matcher,stock_cfg)}
    chosen,rows=_catalog_select(items,'market_weight_catalog_select')
    units=list(market.UNITS)
    if rows:
        name=rows[0]['display']
        if not rows[0]['matched']:
            st.warning('기존 상품명 매칭 규칙 미연결 — 원본 옵션명: '+', '.join(r['label'] for r in rows))
        else:
            saved=cfg['weights'].get(name); info=comparison.get(name,{})
            if name in issues: st.warning(issues[name]+' — 현재 규격 확인 후 다시 저장하거나 삭제하세요.')
            st.caption(f'연결 상품: {name} · 장보기 규격: '+', '.join(dict.fromkeys(r['spec'] for r in rows)))
            if info.get('hint'): st.caption('기존 표현 규칙 참고: '+info['hint'])
            default_u=saved['unit'] if saved else (info.get('unit') or '통')
            default_v=market.weight_target(saved) if saved else (info.get('target') or 'g')
            with st.form(f'market_unit_form_{name}'):
                c1,c2,c3=st.columns(3)
                u=c1.selectbox('기준 1단위',units,index=units.index(default_u))
                factor=c2.number_input('환산 수량',min_value=0.000001,value=float(market.weight_factor(saved)) if saved else None,format='%.6f')
                v=c3.selectbox('환산 단위',units,index=units.index(default_v))
                # The usual summary target is the actual general sale unit, or legacy g.
                summary_default=(saved.get('summary_unit',market.weight_target(saved)) if saved else (info.get('normal_unit') or default_v))
                summary=st.selectbox('일반 주문이 없을 때 합계 기준 단위',units,index=units.index(summary_default))
                if st.form_submit_button('환산규칙 저장'):
                    try:
                        w=market.clean_weight({'unit':u,'target':v,'factor':factor,'summary_unit':summary})
                        sale_units={market.spec_amount(r['label'])[0] for r in rows if r['enabled']}
                        if not sale_units.issubset({u,v}): raise ValueError('장보기 판매 단위가 설정한 두 단위에 포함되어야 합니다.')
                        cfg['weights'][name]=w; market.remember_rule(cfg,'weights',name,rows); _save(cfg)
                    except (ValueError,ArithmeticError,TypeError) as e: st.error(str(e))
            if st.button('선택 상품 환산규칙 삭제',disabled=not saved,key=f'market_weight_delete_{name}'):
                cfg['weights'].pop(name,None); market.remember_rule(cfg,'weights',name,None); _save(cfg)
    st.markdown('---')
    st.markdown('#### 등록된 단위 환산규칙')
    if cfg['weights']:
        linked={r['display'] for r in items if r['matched']}
        st.dataframe(pd.DataFrame([{'상품명':n,'환산규칙':f"1{v['unit']} = {market.weight_factor(v):f}{market.weight_target(v)}",'상태':issues.get(n,'연결됨' if n in linked else '연결 확인 필요')} for n,v in cfg['weights'].items()]),hide_index=True,use_container_width=True)
        orphan=[n for n in cfg['weights'] if n not in linked]
        if orphan:
            with st.expander('연결 확인 필요 규칙 삭제',expanded=False):
                n=st.selectbox('삭제할 기존 환산규칙',orphan,key='market_weight_orphan')
                if st.button('선택 규칙 삭제',key='market_weight_orphan_delete'):
                    cfg['weights'].pop(n,None); market.remember_rule(cfg,'weights',n,None); _save(cfg)
    else: st.caption('등록된 환산규칙 없음')


def render_pricing(cfg,a):
    import market_pricing as mp
    conf=mp.validate(cfg.get('pricing',{})); settings=conf['settings']
    st.caption('동일 상품의 최소 판매 규격을 자동으로 선택합니다. 품절(재고 0)도 포함하며, 전시중지 상품은 아래 제외 목록에서 관리하세요. 설정 저장만으로 판매가는 변경되지 않습니다.')
    with st.form('market_pricing_settings'):
        st.markdown('#### 기본 가격책정 설정')
        c1,c2=st.columns(2)
        labels={'normal':'일반배송 계약단가 (원)','dawn':'새벽배송 계약단가 (원)','dawn_share':'새벽배송 주문 비중 (%)','recovery':'배송비 회수율 (%)','free':'무료배송 기준 (원)','minimum':'최소 판매가 (원)','round':'가격 올림 단위 (원)','pack':'상품당 소분비 (원)'}
        values={}
        for i,k in enumerate(labels):
            with (c1 if i%2==0 else c2):
                pct=k in ('dawn_share','recovery')
                values[k]=st.number_input(labels[k],min_value=0.0 if pct else (1 if k in ('free','round') else 0),max_value=100.0 if pct else 999999990,value=float(settings[k]) if pct else int(settings[k]),step=1.0 if pct else 1)
        if st.form_submit_button('💾 가격책정 규칙 저장',use_container_width=True):
            cfg['pricing']=mp.validate({**conf,'settings':values}); _save(cfg)
    st.caption(f"저장된 판매가 반영 배송비율: {mp.shipping_rate(settings)*100:.3f}%")
    with st.expander(f'🚫 가격책정 제외 상품 관리 ({len(conf["excluded"])}개)',expanded=False):
        st.caption('수정양식에는 전시상태가 없습니다. 전시중지 상품번호를 직접 추가하고 재전시할 때 제거하세요. 재고가 0이라는 이유로는 제외하지 않습니다. 기존 전달 CSV의 전시중지 10개가 초기값이며 현재 상태를 확인하세요.')
        with st.form('market_price_excluded_form'):
            txt=st.text_area('제외 상품번호 (줄바꿈 또는 쉼표로 구분)',value='\n'.join(conf['excluded']),height=180,key='market_price_excluded_ids')
            if st.form_submit_button('💾 제외 목록 저장',use_container_width=True):
                ids=mp.excluded_ids(txt)
                if set(ids)&set(cfg['categories'].values()):
                    st.error('장보기 카테고리 상품번호가 포함되어 있습니다. 일반상품 상품번호만 등록하세요.')
                else:
                    cfg['pricing']=mp.validate({**conf,'excluded':ids}); _save(cfg)
    st.markdown('#### 상품별 가격책정 규칙 (예외 설정)')
    st.caption('기본 상품은 별도 설정이 필요 없습니다. 지정 중량·판매가 비율·고정가만 필요할 때 설정하세요. 기준 일반상품과 기준 수량은 항상 자동으로 선정됩니다.')
    items,matcher=_catalog(cfg,a)
    names=sorted(set([r['name'] for r in conf['rules'] if r['method']!='proportional']+[r['display'] if r['matched'] else r['name'] for r in items]))
    name=st.selectbox('상품명 검색',names,index=None,placeholder='상품명 검색 또는 선택',key='market_price_rule_name')
    if name:
        item=next((r for r in items if (r['display'] if r['matched'] else r['name'])==name),None)
        existing=mp.find_rule(conf['rules'],item['label'] if item else name,matcher)
        try: u,q=market.spec_amount(item['label']) if item else ('g',100)
        except ValueError: u,q='g',100
        old=existing or {'name':name,'title':'','base_qty':1,'unit':u,'qty':float(q),'method':'proportional','amount':float(q)}
        with st.form('market_price_product_'+name):
            c1,c2=st.columns(2)
            with c1:
                qty=st.number_input('장보기 적용 규격 수량 (예외 규칙에만 사용)',min_value=0.001,value=float(old['qty']),step=1.0)
                unit=st.selectbox('장보기 적용 규격 단위',market.UNITS,index=market.UNITS.index(old['unit']))
            with c2:
                methods={'proportional':'기본 규칙 적용 (자동 선정)','weight':'지정 중량 기준','ratio':'일반상품 판매가의 1/N','fixed':'고정 판매가'}
                method=st.selectbox('가격책정 방식',list(methods),index=list(methods).index(old['method']),format_func=lambda k:methods[k])
                amount=st.number_input('예외 설정값 (지정 g / 나눌 수 N / 고정 판매가 원)',min_value=0.001,value=float(old['amount']),step=1.0)
            st.caption('기본 규칙은 실제 판매 규격을 자동으로 사용합니다. 예외 규칙은 장보기 적용 규격이 달라지면 확인 필요로 분류합니다.')
            if st.form_submit_button('💾 상품별 규칙 저장',use_container_width=True):
                rule={**old,'unit':unit,'qty':qty,'method':method,'amount':amount}
                cfg['pricing']=mp.validate({**conf,'rules':[r for r in conf['rules'] if r['name']!=old['name']]+[rule]}); _save(cfg)
        if existing and st.button('선택 상품 기본 규칙으로 되돌리기',key='market_price_delete_'+name):
            # Keep legacy matching metadata (including the confirmed mushroom pack conversion).
            updated=[{**r,'method':'proportional'} if r['name']==existing['name'] else r for r in conf['rules']]
            cfg['pricing']=mp.validate({**conf,'rules':updated}); _save(cfg)
    labels={'weight':'지정 중량','ratio':'판매가 비율','fixed':'고정 판매가'}
    exceptions=[r for r in conf['rules'] if r['method']!='proportional']
    with st.expander(f'📋 등록된 상품별 예외 가격책정 규칙 ({len(exceptions)}종)',expanded=False):
        if exceptions:
            st.dataframe(pd.DataFrame([{'상품명':r['name'],'장보기 규격':f"{r['qty']:g}{r['unit']}",'방식':labels[r['method']],'설정값':r['amount']} for r in exceptions]),hide_index=True,use_container_width=True)
        else: st.caption('등록된 예외 규칙 없음')


def render_price_calculation(cfg,a,rows,f,header,source,matcher,price_inputs):
    import hashlib
    import market_pricing as mp
    st.markdown('#### 💰 가격 자동 계산')
    st.caption('수정양식의 일반상품 판매가와 장보기 규격을 비교합니다. 일반상품 판매가는 변경하지 않습니다. 가격 변경 파일은 옵션·재고 편집 파일과 별도로 생성하세요.')
    conf=mp.validate(cfg.get('pricing',{}))
    token=hashlib.sha256(json.dumps([source,conf,a['load_mapping_rules'](),cfg['categories'],cfg.get('weights',{}),'auto-min-v1'],ensure_ascii=False,sort_keys=True,default=str).encode()).hexdigest()[:20]
    cached=st.session_state.get('market_price_result')
    if st.button('자동 가격 계산',use_container_width=True,key='market_price_calculate') or not cached or cached[0]!=token:
        normal,parents=price_inputs
        results=mp.calculate(rows,normal,parents,conf,matcher,cfg.get('weights',{}))
        cached=(token,results); st.session_state['market_price_result']=cached
    results=cached[1]
    normal,_=price_inputs
    excluded=set(conf['excluded'])
    excluded_rows=[{'상품번호':r['product'],'상품명':r['title']} for r in normal if r['product'] in excluded]
    with st.expander(f'🚫 이번 수정양식에서 제외된 일반상품 ({len(excluded_rows)}개)',expanded=False):
        if excluded_rows: st.dataframe(pd.DataFrame(excluded_rows),hide_index=True,use_container_width=True)
        else: st.caption('제외 목록에 해당하는 일반상품이 없습니다.')
        st.caption('전시중지 목록은 가격책정 규칙에서 관리합니다. 재고 0 상품도 기준에 포함합니다.')
    def records(rs):
        return [{'카테고리':r['category'],'상품명':r['name'],'옵션명':r['label'],'기준 일반상품':r['reference'],'기준 규격':r['reference_spec'],'기준 판매가':r['reference_price'],'현재 판매가':r['current'],'추천가':r['recommended'],'적용 판매가':r['apply'],'옵션 추가금액':r['apply']-r['base'] if r['apply'] is not None else None,'결과':r['status'],'확인 내용':r['reason']} for r in rs]
    st.dataframe(pd.DataFrame(records(results)),hide_index=True,use_container_width=True)
    for status,emoji in [('상한선 적용','📋'),('확인 필요','⚠️')]:
        group=[r for r in results if r['status']==status]
        with st.expander(f'{emoji} {"상한선 적용 상품" if status=="상한선 적용" else "가격 확인 필요 상품"} ({len(group)}개 옵션)',expanded=False):
            if group: st.dataframe(pd.DataFrame(records(group)),hide_index=True,use_container_width=True)
            else: st.caption('해당 상품 없음')
    st.caption('확인 필요 상품은 현재가를 유지합니다. 직접 수정하는 경우 해당 가격과 판매 규격을 확인하세요. 중복 카테고리 상품의 판매가는 같아야 합니다.')
    # A separate editor allows intentional manual overrides without silently changing stock or options.
    frame=pd.DataFrame([{'카테고리':r['category'],'상품명':r['name'],'옵션명':r['label'],'현재 판매가':r['current'],'적용 판매가':r['apply'] if r['apply'] is not None else r['current']} for r in results])
    with st.expander('💰 추천가 반영 및 개별 가격 수정',expanded=False):
        edited=st.data_editor(frame,hide_index=True,disabled=['카테고리','상품명','옵션명','현재 판매가'],num_rows='fixed',key='market_price_ed_'+token,use_container_width=True,column_config={'적용 판매가':st.column_config.NumberColumn(min_value=0,step=10,required=True)})
        prices={(r['product'],r['id']):v for r,v in zip(results,edited['적용 판매가']) if not pd.isna(v)}
        changed=[r for r in results if prices.get((r['product'],r['id']),r['current'])!=r['current']]
        if not changed: st.caption('변경할 가격이 없습니다.'); return
        groups={}
        for r in results: groups.setdefault(mp.norm(r['name']),[]).append(r)
        for group in groups.values():
            if len(group)>1 and any(r in changed for r in group) and len({prices.get((r['product'],r['id']),r['current']) for r in group})!=1:
                st.warning('중복 카테고리 가격 불일치: '+group[0]['name']); return
        fingerprint=hashlib.sha256(repr(sorted(prices.items())).encode()).hexdigest()[:16]
        st.caption(f'{len(changed)}개 옵션 가격 변경 예정. 다운로드 후 판매자센터에서 반영하세요.')
        if st.checkbox('가격과 옵션가 한도를 확인했습니다.',key='market_price_confirm_'+token+fingerprint):
            wb=load_workbook(io.BytesIO(f.getvalue()))
            try:
                mp.export_prices(wb.active,header,rows,results,prices)
                out=io.BytesIO(); wb.save(out)
                st.download_button('가격 수정양식 다운로드',out.getvalue(),'천원의장보기_가격수정.xlsx','application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',key='market_price_download_'+fingerprint)
            except ValueError as e: st.warning(str(e))
            finally: wb.close()


def render_stock(cfg,a):
    import hashlib
    st.caption('장보기 판매 옵션 및 재고를 관리합니다. 일반상품은 변경하지 않습니다.')
    if not cfg['categories']:
        st.info('상품목록 관리에서 카테고리 상품번호를 먼저 저장하세요.'); return
    mode=st.radio('입력 방식',['수동','자동'],horizontal=True,key='market_stock_input_mode')
    if mode=='자동':
        st.subheader('자동 실행')
        if st.button('불러오기',use_container_width=True,key='market_live_fetch'):
            st.session_state.pop('market_live_stock',None)
            st.session_state['market_live_stock']=market.fetch_live_options(cfg)
            st.session_state['market_stock_revision']=st.session_state.get('market_stock_revision',0)+1
        rows=st.session_state.get('market_live_stock',[])
        if not rows: return
        if {r['product'] for r in rows}!=set(cfg['categories'].values()): st.warning('카테고리 변경됨. 다시 조회하세요.'); return
        stock_only=any('price' not in r for r in rows)
        if stock_only:
            st.info('기존 중계서버: 재고 변경은 가능하며, 옵션 구성 변경은 중계서버 업데이트 후 가능합니다.')
            rows=[{**r,'price':r.get('price',0)} for r in rows]
        source=str(st.session_state.get('market_stock_revision',0))
        f=None
    else:
        st.subheader('엑셀 파일 불러오기')
        f=st.file_uploader('스마트스토어 수정양식 엑셀(.xlsx)을 업로드하세요',type=['xlsx'],key='market_stock_xlsx')
        if not f: return
        stock_only=False
        source=hashlib.sha256(f.getvalue()).hexdigest()[:20]
        wb=load_workbook(io.BytesIO(f.getvalue())); ws=wb.active
        try:
            header=next((r for r in range(1,min(ws.max_row,15)+1) if '옵션번호' in [c.value for c in ws[r]] and '상품번호' in [c.value for c in ws[r]]),None)
            if header is None: raise ValueError('상품번호/옵션번호 열을 찾을 수 없습니다.')
            rows,_=market.excel_options(ws,header,cfg)
            market_sales.excel_prices(ws,header,rows)
            try:
                import market_pricing as mp
                price_inputs=mp.read_prices(ws,header,cfg)
                price_error=None
            except Exception as e:
                price_inputs=None; price_error=str(e)
        finally: wb.close()
        del wb,ws
    matcher=a['build_mapping_matcher'](a['load_mapping_rules']())
    if mode=='수동':
        with st.expander('💰 가격 자동 계산',expanded=False):
            if price_error: st.warning('가격정보 확인 필요: '+price_error)
            else:
                try: render_price_calculation(cfg,a,rows,f,header,source,matcher,price_inputs)
                except Exception as e: st.warning('가격 계산 확인 필요: '+str(e))
    else:
        st.caption('가격책정은 수동 모드에서 최신 전체 상품 수정양식으로 계산·다운로드하세요. 자동 API 가격 변경은 지원하지 않습니다.')
    available=[c for c in market.CATEGORIES if any(r['category']==c for r in rows)]
    if not available: st.warning('저장된 카테고리 옵션이 없습니다.'); return
    cat=st.selectbox('카테고리 선택',available,key='market_sales_category_'+mode)
    selected=[r for r in rows if r['category']==cat]
    mapped=market.catalog_items({'options':selected},matcher)
    key=mode+'_'+source+'_'+cat
    df=pd.DataFrame([{'상품명':r['display'] if r['matched'] else r['name'],'옵션명':r['label'],
        '추가금액':r['price'],'현재 재고':r['stock'],'변경 재고':r['stock']} for r in mapped])
    if stock_only:
        df=df.drop(columns=['추가금액'])
    else:
        st.caption('행 왼쪽 체크박스로 선택한 뒤 표 상단 삭제 버튼을 사용하세요. 옵션명 변경·삭제 전 재고를 0으로 적용하고 다시 불러오세요. 신규 행은 아래 상품 추가에서 입력하세요.')
    editor_key='market_sales_edit_'+key+'_v2'
    edited=st.data_editor(df,hide_index=True,disabled=[c for c in df.columns if c not in (('변경 재고',) if stock_only else ('옵션명','변경 재고'))],num_rows='fixed' if stock_only else 'dynamic',
        column_config={'변경 재고':st.column_config.NumberColumn(min_value=0,step=1,required=True)},key=editor_key,use_container_width=True)
    # Streamlit's original positional deltas preserve the option-ID binding after deleting rows.
    state=st.session_state.get(editor_key,{})
    try: edits=market_sales.editor_edits(df.to_dict('records'),state)
    except ValueError as e: st.warning(str(e)); return
    additions=pd.DataFrame(columns=['신규 옵션명','추가금액'])
    if not stock_only:
        with st.expander('➕ 상품 추가',expanded=False):
            st.caption('표 아래 + 버튼으로 추가하세요. 신규 옵션 재고는 0입니다. 추가금액은 상품 기본 판매가에 더해지는 금액입니다.')
            additions=st.data_editor(pd.DataFrame({'신규 옵션명':pd.Series(dtype='str'),'추가금액':pd.Series(dtype='int64')}),
                num_rows='dynamic',hide_index=True,use_container_width=True,key='market_sales_add_'+key,
                column_config={'추가금액':st.column_config.NumberColumn(step=1,default=0)})
    try:
        plan=market_sales.plan(selected,edits,additions.to_dict('records'),matcher)
    except ValueError as e:
        st.warning(str(e)); return
    if not plan['changes']: return
    st.markdown('#### 변경사항 미리보기')
    st.dataframe(pd.DataFrame(plan['changes']),hide_index=True,use_container_width=True)
    if plan['structural']:
        st.warning('옵션 추가·삭제·이름 변경은 기존 주문 취소 시 재고 복구에 영향을 줄 수 있습니다. 진행 중 주문을 확인하세요. 규격 변경은 새 옵션으로 등록합니다.')
    fingerprint=hashlib.sha256(json.dumps(plan,ensure_ascii=False,sort_keys=True).encode()).hexdigest()[:20]
    checked=st.checkbox('변경사항과 실제 재고를 확인했습니다.',key='market_sales_confirm_'+fingerprint)
    if mode=='자동':
        if plan['structural']:
            st.caption('옵션 구성 수정은 새 중계서버의 구조 변경 기능을 활성화한 경우에만 가능합니다. 전체 상품 수정 API 특성상 선택한 카테고리의 모든 옵션 재고를 0으로 적용한 뒤 다시 불러와야 합니다.')
            if any(r['stock'] for r in plan['expected']):
                st.warning('선택 카테고리에 판매 중인 재고가 있습니다. 먼저 전체 옵션의 재고를 0으로 수정한 후 다시 불러오세요.'); return
        if st.button('변경사항 적용',disabled=not checked,key='market_sales_apply_'+fingerprint):
            try:
                if plan['structural']:
                    market_sales.push_structure(plan)
                    live=market.fetch_live_options(cfg)
                    new=market.replace_catalog(market.load_config(),live,'판매상품 관리(자동)',matcher,_stock_config())
                    _save(new,catalog=True,notice=True)
                else:
                    absolute={(plan['product'],r['id']):r['stock'] for r in plan['desired']}
                    result=market.push_live_options(selected,absolute=absolute)
                    st.success(f"변경 옵션 {result.get('sent',0)}개. 다시 불러오세요.")
            except Exception as e:
                st.error(f'적용 또는 재조회 실패: {e}. 실제 스마트스토어 반영 여부를 확인하고 다시 불러오세요.')
            finally:
                st.session_state.pop('market_live_stock',None)
    elif checked:
        if plan['structural']:
            st.warning('옵션 구조 수정양식은 네이버 업로드 검증 전 초안입니다. 신규 옵션번호 빈칸·삭제 행 처리 규칙은 판매자센터에서 확인 후 사용하세요. 업로드 성공 후 상품목록을 다시 가져오세요.')
        wb=load_workbook(io.BytesIO(f.getvalue())); ws=wb.active
        try:
            market_sales.export_excel(ws,header,rows,plan)
            out=io.BytesIO(); wb.save(out)
            name='천원의장보기_옵션수정_검증용초안.xlsx' if plan['structural'] else '천원의장보기_재고수정.xlsx'
            st.download_button('수정양식 다운로드'+(' (검증용 초안)' if plan['structural'] else ''),out.getvalue(),name,'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        finally: wb.close()


def render_backup(cfg):
    st.caption('Render 영구 저장소의 장보기 설정만 백업합니다. 기존 설정은 건드리지 않습니다.')
    st.download_button('장보기 설정 백업',json.dumps(cfg,ensure_ascii=False,indent=2).encode(),'market_v1.json','application/json')
    f=st.file_uploader('장보기 설정 복원',type=['json'],key='market_backup_upload')
    if f and st.button('복원 적용'):
        _save(market.validate_config(json.loads(f.getvalue().decode('utf-8'))),catalog=True)
