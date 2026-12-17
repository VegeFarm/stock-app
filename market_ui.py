"""Streamlit pages for the independent thousand-won market menu."""
import io
import json
import pandas as pd
import streamlit as st
from openpyxl import load_workbook
import market
import market_sales
import market_catalog_edit as catalog_edit


def _catalog(cfg,a):
    matcher=a['build_mapping_matcher'](a['load_mapping_rules']())
    return market.catalog_items(cfg,matcher),matcher


def _group_label(rows):
    return rows[0]['display'] if rows[0]['matched'] else rows[0]['name']+' (미매칭)'


def _show_catalog_history(cfg):
    history=cfg['catalog_history']; recent=history[-1] if history else None
    events=recent['events'] if recent and st.session_state.get('market_recent_notice')==recent.get('at') else []
    # Scope styling to the recent changes expander.
    css=[]
    for key,active,bg,fg in [('market_recent_changes',bool(events),'#fff0ce','#704900')]:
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
    ('💰 가격책정 규칙', '가격책정 규칙'),
    ('📋 상품목록 관리', '상품목록 관리'),
    ('⚙️ 자동배분 규칙', '자동배분 규칙'),
    ('📁 설정 백업/복원', '설정 백업/복원'),
]


def render_market_navigation():
    # Only shown inside the market page, like bulk stock's internal menu.
    names = [name for _, name in MARKET_PAGES]
    current = st.session_state.get('market_page', '주문 출력')
    if current == '재고관리':
        current = '판매상품 관리'
    if current == '카테고리 연동':
        current = '상품목록 관리'
    if st.session_state.get('market_nav_radio') not in names:
        st.session_state.pop('market_nav_radio', None)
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
        import market_allocation as allocation
        try:
            bulk=allocation.read_bulk()
            if allocation.sync(bulk,cfg,_catalog(cfg,app)[1]): allocation.write_bulk(bulk)
        except Exception as exc:
            st.warning(f"자동배분 설정 동기화 확인 필요: {exc}")
        if page=='상품목록 관리': render_categories(cfg,app)
        elif page=='판매상품 관리': render_stock(cfg,app)
        elif page=='가격책정 규칙': render_pricing(cfg,app)
        elif page=='자동배분 규칙': allocation.render(cfg,app)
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
    st.download_button('⬇️ 제품별 개수 PDF 다운로드',a['build_summary_pdf'](summary, title='제품별 개수 (천원의 장보기)'),'천원의장보기_제품별개수.pdf','application/pdf',use_container_width=True)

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
    # 구분용 스티커는 정렬/제외/집계가 끝난 뒤 첫 칸에만 추가합니다.
    print_stickers = ['천원의장보기'] + sorted(stickers) if stickers else []
    sticker_count_text = (f'총 {len(print_stickers)}개 (상품 {len(stickers)}개 + 구분용 1개)'
                          if print_stickers else '총 0개')
    st.caption(f"{sticker_count_text} · 페이지당 65칸 · 글자 {a['STICKER_FONT_SIZE']}pt · 용지 21×29.5cm · 여백 L/R0.4 T1.1 B1.0cm · 라벨 3.82×2.11cm · 가로간격 0.3cm(자동보정) (제외 {excluded_count}개)")
    if stickers:
        st.download_button('⬇️ 스티커용지 PDF 다운로드',a['build_sticker_pdf'](print_stickers),'천원의장보기_스티커용지.pdf','application/pdf',use_container_width=True)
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


def _stage_catalog(cfg,rows,source,matcher):
    preview=market.preview_catalog(cfg,rows,matcher)
    st.session_state['market_catalog_pending']={'preview':preview,'source':source}
    st.session_state.pop('market_catalog_delete_confirm',None)
    st.session_state.pop('market_catalog_policy',None)


def _catalog_change_table(events):
    if events:
        st.dataframe(pd.DataFrame([{'구분':e['type'],'상품명':e['name'],'변경 전':e['before'],'변경 후':e['after'],'상세':e['detail']} for e in events]),hide_index=True,use_container_width=True)
    else: st.caption('상품목록 변경사항 없음')


def _render_catalog_pending(cfg,matcher):
    pending=st.session_state.get('market_catalog_pending')
    if not pending: return
    preview=pending['preview']
    if preview['state']!=market.catalog_state(cfg):
        st.session_state.pop('market_catalog_pending',None)
        st.warning('저장된 상품목록이 변경되어 미리보기를 취소했습니다. 다시 불러오세요.')
        return
    st.markdown('#### 상품목록 변경사항 미리보기')
    st.caption(pending['source']+' · 아직 저장되지 않았습니다.')
    missing=preview['omitted']; missing_cats=preview['missing_categories']
    cols=st.columns(3)
    for col,label,n in zip(cols,['현재 옵션','불러온 옵션','누락된 기존 옵션'],[len(cfg['options']),len(preview['incoming']),len(missing)]): col.metric(label,n)
    if missing_cats: st.warning('엑셀에 없는 카테고리: '+', '.join(missing_cats)+' — 해당 카테고리는 삭제할 수 없습니다.')
    keep=True
    if missing:
        st.warning(f'기존 옵션 {len(missing)}개가 불러온 목록에 없습니다. 기본값은 기존 옵션 유지입니다.')
        with st.expander(f'누락된 기존 옵션 ({len(missing)}개)',expanded=True):
            st.dataframe(pd.DataFrame([{'카테고리':o['category'],'상품명 / 규격':market.option_text(o['label']),'옵션번호':o['id']} for o in missing]),hide_index=True,use_container_width=True)
        if not missing_cats:
            keep=st.radio('누락 옵션 처리',['누락된 기존 상품 유지 (권장)','누락된 기존 상품 삭제'],key='market_catalog_policy')=='누락된 기존 상품 유지 (권장)'
    events=preview['keep_events'] if keep else preview['replace_events']
    counts=pd.Series([e['type'] for e in events],dtype=str).value_counts(sort=False)
    if not keep:
        st.caption(f'실제 삭제되는 기존 옵션번호: {len(missing)}개 (옵션번호 변경도 포함)')
    if keep and missing and preview['added']:
        st.caption('옵션번호가 변경된 상품은 기존 번호와 새 번호가 함께 남을 수 있습니다. 네이버의 실제 옵션번호를 확인하세요.')
    if len(counts): st.caption(' · '.join(f'{k} {v}건' for k,v in counts.items()))
    _catalog_change_table(events)
    st.caption(f"저장 후 전체 옵션: {len(preview['incoming'])+(len(missing) if keep else 0)}개")
    def commit():
        try:
            latest=market.load_config()
            new=market.replace_catalog(latest,preview['incoming'],pending['source'],matcher,keep_missing=keep,expected_state=preview['state'])
            # Clear preview only after successful persistence.
            market.save_config(new)
            st.session_state.pop('market_catalog_pending',None)
            st.session_state['market_recent_notice']=new['catalog_updated_at']
            st.session_state.pop('market_live_stock',None)
            st.session_state['market_stock_revision']=st.session_state.get('market_stock_revision',0)+1
            st.session_state['market_catalog_feedback']='상품목록 저장 완료'
            st.rerun()
        except Exception as e: st.error(f'저장 실패 — {e}')
    left,right=st.columns(2)
    if left.button('취소',key='market_catalog_cancel',use_container_width=True):
        st.session_state.pop('market_catalog_pending',None); st.rerun()
    if keep or not missing:
        if right.button('상품목록 저장',key='market_catalog_commit_keep',use_container_width=True): commit()
    else:
        if right.button('상품목록 저장',key='market_catalog_commit_delete',use_container_width=True):
            if hasattr(st,'dialog'):
                @st.dialog('누락 상품 삭제 확인')
                def confirm_delete():
                    st.warning(f'기존 옵션 {len(missing)}개를 프로그램 상품목록에서 삭제하시겠습니까? 네이버 실제 상품은 변경되지 않습니다.')
                    c1,c2=st.columns(2)
                    if c1.button('취소',key='market_catalog_dialog_cancel'): st.rerun()
                    if c2.button('삭제 및 저장',key='market_catalog_dialog_commit'): commit()
                confirm_delete()
            else:
                st.session_state['market_catalog_delete_confirm']=True
        if not hasattr(st,'dialog') and st.session_state.get('market_catalog_delete_confirm'):
            st.warning(f'기존 옵션 {len(missing)}개를 삭제하시겠습니까?')
            if st.button('삭제 및 저장',key='market_catalog_inline_commit'): commit()


def _render_catalog_restore(cfg,matcher):
    backups=cfg['catalog_backups']
    with st.expander(f'상품목록 복원 (최근 {len(backups)}/5회)',expanded=False):
        st.caption('상품목록만 복원합니다. 가격책정·재고·매칭 규칙 및 네이버 상품은 변경하지 않습니다.')
        if not backups:
            st.caption('복원 가능한 백업이 없습니다. 다음 상품목록 저장부터 생성됩니다.'); return
        eligible=[i for i in reversed(range(len(backups))) if backups[i]['categories']==cfg['categories']]
        if not eligible:
            st.warning('현재 카테고리 상품번호와 일치하는 백업이 없습니다.'); return
        if len(eligible)!=len(backups): st.caption('카테고리 상품번호가 다른 백업은 복원 대상에서 제외됩니다.')
        state=market.catalog_state(cfg)
        i=st.selectbox('복원할 상품목록',eligible,format_func=lambda i:backups[i]['at'].replace('T',' ')+' · '+str(len(backups[i]['options']))+'개 옵션',key='market_catalog_restore_select_'+state[:16])
        events=market.catalog_diff(cfg['options'],backups[i]['options'],matcher)
        _catalog_change_table(events)
        st.caption(f"전체 옵션 {len(cfg['options'])}개 → {len(backups[i]['options'])}개")
        if st.checkbox('복원할 목록을 확인했습니다.',key=f'market_catalog_restore_confirm_{state[:16]}_{i}'):
            if st.button('선택 목록 복원',key=f'market_catalog_restore_commit_{state[:16]}_{i}'):
                try:
                    latest=market.load_config()
                    new=market.restore_catalog(latest,i,matcher,expected_state=state)
                    st.session_state.pop('market_catalog_pending',None)
                    _save(new,catalog=True,notice=True)
                except Exception as e: st.error(str(e))


def _remember_catalog_template(data,cfg,*,force=False):
    # Both existing upload locations feed the same persistent structural-edit template.
    # Never re-save old session bytes when navigating back to a page.
    from hashlib import sha256
    token=sha256(data).hexdigest()
    seen=set(st.session_state.get('market_catalog_template_seen_tokens',[]))
    if token in seen and not force:
        return
    catalog_edit.save_template(data,cfg)
    seen.add(token)
    st.session_state['market_catalog_template_seen_tokens']=list(seen)
    st.session_state.pop('market_catalog_template_warning',None)


def _reset_catalog_upload():
    st.session_state.pop('market_catalog_pending',None)
    st.session_state.pop('market_catalog_upload_seen',None)
    st.session_state.pop('market_catalog_upload_error',None)


def _auto_stage_catalog_upload(cfg,f,matcher):
    """One preview per selected file; reruns after save/cancel never re-stage it."""
    if f is not None:
        from hashlib import sha256
        token=sha256(f.getvalue()).hexdigest()
        if st.session_state.get('market_catalog_upload_seen')!=token:
            st.session_state['market_catalog_upload_seen']=token
            st.session_state.pop('market_catalog_pending',None)
            st.session_state.pop('market_catalog_upload_error',None)
            try:
                wb=load_workbook(io.BytesIO(f.getvalue()),read_only=False); ws=wb.active
                try:
                    header=next((r for r in range(1,min(ws.max_row,15)+1) if '옵션번호' in [c.value for c in ws[r]] and '상품번호' in [c.value for c in ws[r]]),None)
                    if header is None: raise ValueError('상품번호/옵션번호 열을 찾을 수 없습니다.')
                    if not cfg['categories']: raise ValueError('상품번호를 먼저 저장하세요.')
                    rows,_=market.excel_options(ws,header,cfg,allow_partial=True)
                    _stage_catalog(cfg,rows,'수동',matcher)
                    try:
                        _remember_catalog_template(f.getvalue(),cfg,force=True)
                    except (ValueError,OSError) as e:
                        st.session_state['market_catalog_template_warning']=str(e)
                finally: wb.close()
            except Exception as e:
                st.session_state['market_catalog_upload_error']=f'엑셀 불러오기 실패 — 기존 저장 목록 유지: {e}'


def render_categories(cfg,a):
    st.caption('상품번호와 옵션정보를 최초 한 번 저장합니다. 불러온 목록은 변경사항을 확인한 뒤 저장합니다.')
    feedback=st.session_state.pop('market_catalog_feedback',None)
    if feedback: st.success(feedback)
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
    # Catalog import is Excel-only. Keep the live-option API for stock allocation.
    pending=st.session_state.get('market_catalog_pending')
    if pending and pending.get('source')=='자동':
        st.session_state.pop('market_catalog_pending',None)
        st.session_state.pop('market_catalog_delete_confirm',None)
        st.session_state.pop('market_catalog_policy',None)
    st.session_state.pop('market_catalog_import_mode',None)
    st.caption('스마트스토어 상품 수정양식')
    f=st.file_uploader('엑셀 파일 업로드',type=['xlsx'],key='market_catalog_upload',on_change=_reset_catalog_upload)
    _auto_stage_catalog_upload(cfg,f,matcher)
    if st.session_state.get('market_catalog_upload_error'):
        st.error(st.session_state['market_catalog_upload_error'])
    if f is not None:
        st.caption('같은 파일을 다시 확인하려면 업로드 파일을 제거하고 다시 선택하세요.')
    _render_catalog_pending(cfg,matcher)
    _show_catalog_history(cfg)
    _render_catalog_restore(cfg,matcher)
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
    if st.session_state.get('market_catalog_template_warning'):
        st.caption('수정양식 자동 저장 안내: '+st.session_state['market_catalog_template_warning'])
    _render_catalog_add(cfg,matcher)
    _render_catalog_move(cfg,matcher)
    if any(not r['matched'] for r in items):
        st.caption('미매칭 상품은 기존 상품명 매칭 규칙을 확인하세요.')
    st.caption('저장된 상품목록을 사용합니다. 표시된 목록은 실시간 재고가 아닙니다.')



def _catalog_edit_fingerprint(data,*values):
    from hashlib import sha256
    return sha256(data+json.dumps(values,ensure_ascii=False,sort_keys=True).encode()).hexdigest()[:20]


def _catalog_edit_state(cfg):
    # Durable values are not widget-owned keys; switching tabs/categories/import
    # mode cannot cause Streamlit's widget cleanup to erase choices.
    revision=_catalog_edit_fingerprint(b'',cfg['categories'],catalog_edit._signature(cfg['options']))
    state=st.session_state.get('market_catalog_batch_state')
    if not state or state['revision']!=revision:
        state={'revision':revision,'adds':[{'id':0,'cat':next(iter(cfg['categories']),''),'name':'','stock':0}],
               'next_id':1,'deletes':{},'moves':{},'filters':{}}
        st.session_state['market_catalog_batch_state']=state
    return state


def _catalog_widget(state,section,field,value):
    # Restore a widget from the canonical value if it was hidden on a previous run.
    key=f"market_batch_{state['revision']}_{section}_{field}"
    if key not in st.session_state: st.session_state[key]=value
    return key


def _store_widget(key,target,field):
    target[field]=st.session_state[key]


def _new_add_row(state,available):
    i=state['next_id']; state['next_id']+=1
    state['adds'].append({'id':i,'cat':available[0],'name':'','stock':0})


def _drop_add_row(state,i):
    state['adds'][:]=[r for r in state['adds'] if r['id']!=i]


def _choice_token(key):
    return _catalog_edit_fingerprint(b'',key)


def _clear_choices(state,section):
    state[section].clear()
    prefix=f"market_batch_{state['revision']}_{section}_"
    for key in list(st.session_state.keys()):
        if key.startswith(prefix): st.session_state.pop(key,None)


def _cancel_move(state,token):
    state['moves'].pop(token,None)
    st.session_state.pop(f"market_batch_{state['revision']}_moves_{token}",None)


def _catalog_edit_source(cfg):
    try:
        data,stamp=catalog_edit.read_template(cfg)
        return data,stamp,''
    except (ValueError,OSError) as e:
        return None,'',str(e)
    except Exception as e:
        return None,'',f'저장된 수정양식을 읽을 수 없습니다: {e}'


def _catalog_source_note(source):
    data,stamp,error=source
    st.caption('정확한 상품정보 반영을 위해 작업 전 상품목록 관리에서 최신 상품 수정양식 엑셀을 불러오는 것을 권장합니다.')
    if error: st.warning(error)
    else: st.caption('자동 참조 수정양식 · 저장 시각: '+stamp)
    return data


def _catalog_batch_download(cfg,matcher,data,operation,entries):
    names={'add':'상품추가','delete':'상품삭제','move':'카테고리변경','reorder':'상품순서변경'}
    name=names[operation]
    payload=b''; confirmed=False; filename=f'천원의장보기_{name}_수정양식.xlsx'
    label={'move':'카테고리 변경 수정엑셀 다운로드','reorder':'순서 변경 수정엑셀 다운로드'}.get(operation,'수정엑셀 다운로드')
    if data and entries:
        try:
            payload,info=(catalog_edit.export_reorder(data,cfg,entries) if operation=='reorder' else catalog_edit.export_batch(data,cfg,operation,entries,matcher))
            st.caption(f"선택 {info['count']}개 · 수정 대상 카테고리 {info['parents']}개")
            if info['step']=='zero':
                filename=f'천원의장보기_{name}준비_재고0.xlsx'
                label='재고 0 수정엑셀 다운로드 (변경 준비)'
                st.warning(f"선택한 옵션 중 재고가 남은 {info['zero_count']}개를 먼저 0으로 적용하세요. 상품목록 관리에서 최신 수정양식을 다시 불러온 후 같은 선택으로 구성 변경 엑셀을 다운로드할 수 있습니다.")
            elif operation in ('delete','move'):
                st.warning('삭제/이동용 수정양식은 검증용입니다. 네이버가 기존 옵션번호 생략을 실제 삭제로 처리하는지는 미확인입니다. 업로드 후 확인하고 필요하면 판매자센터에서 직접 삭제하세요.')
            if operation=='reorder':
                st.info('옵션번호별 재고·추가금액·사용여부를 원본 엑셀 그대로 유지합니다. 주문 발생 후 이전 엑셀을 사용하면 재고가 덮어써질 수 있으니 최신 수정양식을 사용하세요. 네이버 반영 후 실제 옵션번호와 재고를 확인하세요.')
            if info['step']!='zero':
                st.caption('변경 대상 카테고리의 표시 번호는 1번부터 다시 정렬됩니다. 기존 옵션의 고유번호는 유지됩니다.')
            st.caption('다운로드만으로 저장된 상품목록이 바뀌지 않습니다. 실제 반영 후 최신 엑셀을 불러오세요.')
            fingerprint=_catalog_edit_fingerprint(data,operation,entries)
            confirmed=st.checkbox('참조 수정양식이 최신이며 변경 내용을 확인했습니다.',key='market_catalog_batch_confirm_'+fingerprint)
        except Exception as e:
            st.warning(str(e)); payload=b''
    st.download_button(label,payload,filename,'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',key='market_catalog_batch_dl_'+operation,disabled=not (payload and confirmed),use_container_width=True)






def _render_catalog_add(cfg,matcher):
    with st.expander('상품 추가·삭제',expanded=False):
        available=[c for c in market.CATEGORIES if c in cfg['categories']]
        if not available:
            st.caption('카테고리 상품번호를 먼저 저장하세요.'); return
        state=_catalog_edit_state(cfg)
        if hasattr(st,'segmented_control'):
            operation=st.segmented_control('작업 선택',['상품 추가','상품 삭제'],default='상품 추가',label_visibility='collapsed',key='market_catalog_operation')
        else:
            operation=st.radio('작업 선택',['상품 추가','상품 삭제'],horizontal=True,label_visibility='collapsed',key='market_catalog_operation')
        if operation is None: return
        data=_catalog_source_note(_catalog_edit_source(cfg))
        entries=[]
        if operation=='상품 추가':
            code='add'
            hdr=st.columns([3,4,2,1]); hdr[0].caption('카테고리'); hdr[1].caption('상품명'); hdr[2].caption('재고 설정')
            for r in list(state['adds']):
                cols=st.columns([3,4,2,1]); i=r['id']; section=f'addrow{i}'
                if r['cat'] not in available: r['cat']=available[0]
                for j,field in enumerate(('cat','name','stock')):
                    key=_catalog_widget(state,section,field,r[field]); args=(key,r,field)
                    with cols[j]:
                        if field=='cat': st.selectbox('카테고리',available,key=key,label_visibility='collapsed',on_change=_store_widget,args=args)
                        elif field=='name': st.text_input('상품명',key=key,placeholder='예: 셀러리악 1통',label_visibility='collapsed',on_change=_store_widget,args=args)
                        else: st.number_input('재고 설정',min_value=0,max_value=99999999,step=1,key=key,label_visibility='collapsed',on_change=_store_widget,args=args)
                cols[3].button('✕',key=f"market_batch_remove_{state['revision']}_{i}",on_click=_drop_add_row,args=(state,i),help='입력 행 삭제')
                if str(r['name']).strip(): entries.append((r['cat'],r['name'],r['stock']))
            st.button('＋ 상품 입력 행 추가',key='market_batch_add_row',on_click=_new_add_row,args=(state,available))
            st.caption(f'추가 예정 상품: {len(entries)}개 · 신규 옵션 추가금액은 0원입니다. 등록 전 판매가를 확인하세요.')
        else:
            code='delete'
            options=sorted(cfg['options'],key=lambda r:(market.option_text(r['label']),r['category'],r['id']))
            current=state['filters'].get('delete',available[0]); current=current if current in available else available[0]
            ck=_catalog_widget(state,'filter','delete',current)
            cat=st.selectbox('카테고리',available,key=ck,on_change=_store_widget,args=(ck,state['filters'],'delete'))
            for r in options:
                if r['category']!=cat: continue
                token=_choice_token(market.option_key(r)); key=_catalog_widget(state,'deletes',token,state['deletes'].get(token,False))
                st.checkbox(market.option_text(r['label']),key=key,on_change=_store_widget,args=(key,state['deletes'],token))
            chosen=[r for r in options if state['deletes'].get(_choice_token(market.option_key(r)),False)]
            entries=[market.option_key(r) for r in chosen]
            st.caption(f'전체 카테고리 삭제 예정: {len(entries)}개')
            if chosen:
                st.dataframe(pd.DataFrame([{'카테고리':r['category'],'옵션명':market.option_text(r['label'])} for r in chosen]),hide_index=True,use_container_width=True)
            st.button('삭제 선택 초기화',key='market_batch_delete_clear',on_click=_clear_choices,args=(state,'deletes'))
        st.markdown('---')
        _catalog_batch_download(cfg,matcher,data,code,entries)


def _reorder_position(state,cat,option_id,position):
    ids=state['orders'][cat]
    if option_id not in ids or not 0<=position<len(ids): return
    old=ids.index(option_id)
    if old==position: return
    ids.insert(position,ids.pop(old))
    state['order_epoch']+=1
    state['order_last']=(cat,option_id)


def _reorder_select(state,cat,option_id,key):
    _reorder_position(state,cat,option_id,int(st.session_state[key])-1)


def _reset_reorder(state):
    state['orders'].clear()
    state['order_epoch']+=1
    state['order_last']=None


def _render_catalog_reorder(cfg,matcher,data,state,available):
    # State is keyed by the complete source revision so a newly imported
    # catalog/template cannot accidentally reuse an obsolete permutation.
    revision=_catalog_edit_fingerprint(data or b'',cfg['categories'],cfg['options'])
    if state.get('order_revision')!=revision:
        state.update(order_revision=revision,orders={},order_epoch=0,order_last=None)
    source_rows=catalog_edit.validate_edit_upload(data,cfg) if data else cfg['options']
    originals={c:catalog_edit.ordered_options(r for r in source_rows if r['category']==c) for c in available}
    available=[c for c in available if originals[c]]
    if not available:
        st.caption('저장된 상품목록이 없습니다.'); return
    category_key='market_reorder_category_'+revision
    current=state.get('order_category',available[0])
    if current not in available: current=available[0]
    if category_key not in st.session_state: st.session_state[category_key]=current
    cat=st.selectbox('카테고리 선택',available,key=category_key,on_change=_store_widget,args=(category_key,state,'order_category'))
    state['order_category']=cat
    for c in available:
        state['orders'].setdefault(c,[str(r['id']) for r in originals[c]])
    ids=state['orders'][cat]; rows={str(r['id']):r for r in originals[cat]}
    st.caption('이동 위치를 직접 선택하거나 위·아래 버튼으로 순서를 조정하세요.')
    # Scope compact button styling to the two arrow buttons only.
    st.markdown("""<style>
    [class*="st-key-market_reorder_buttons_"] [data-testid="stHorizontalBlock"] {gap:4px !important;justify-content:flex-start !important;flex-wrap:nowrap !important;}
    [class*="st-key-market_reorder_buttons_"] [data-testid="stHorizontalBlock"] > div {flex:0 0 auto !important;width:auto !important;min-width:0 !important;}
    [class*="st-key-market_reorder_buttons_"] button {min-width:2rem !important;padding:0.15rem 0.4rem !important;}
    </style>""",unsafe_allow_html=True)
    head=st.columns([1,5,2,2]); head[0].caption('순서'); head[1].caption('상품명'); head[2].caption('이동 위치'); head[3].caption('순서 이동')
    for i,option_id in enumerate(ids):
        token=_choice_token((cat,option_id))
        key=f"market_reorder_{revision}_{state['order_epoch']}_{token}"
        cols=st.columns([1,5,2,2]); cols[0].write(str(i+1))
        name=market.option_text(rows[option_id]['label'])
        if state.get('order_last')==(cat,option_id): cols[1].markdown(':green[**'+name+'**]')
        else: cols[1].write(name)
        with cols[2]:
            st.selectbox('이동 위치',list(range(1,len(ids)+1)),index=i,key=key,label_visibility='collapsed',on_change=_reorder_select,args=(state,cat,option_id,key))
        with cols[3]:
            with st.container(key='market_reorder_buttons_'+token):
                up,down=st.columns(2,gap='small')
                up.button('↑',key=key+'_up',disabled=i==0,on_click=_reorder_position,args=(state,cat,option_id,i-1),help='한 칸 위로')
                down.button('↓',key=key+'_down',disabled=i==len(ids)-1,on_click=_reorder_position,args=(state,cat,option_id,i+1),help='한 칸 아래로')
    entries=[]; count=0
    for c in available:
        original=[str(r['id']) for r in originals[c]]; desired=state['orders'][c]
        if original!=desired:
            entries.append((c,list(desired)))
            count+=sum(a!=b for a,b in zip(original,desired))
    st.markdown('---')
    left,right=st.columns([3,1]); left.markdown(f'**전체 순서 변경 예정 ({count}개 상품 · {len(entries)}개 카테고리)**')
    right.button('변경 초기화',key='market_reorder_reset',on_click=_reset_reorder,args=(state,))
    for c,desired in entries:
        original=[str(r['id']) for r in originals[c]]
        st.caption(f'{c} · {sum(a!=b for a,b in zip(original,desired))}개 상품 위치 변경')
    _catalog_batch_download(cfg,matcher,data,'reorder',entries)


def _toggle_catalog_move():
    st.session_state['market_catalog_move_open']=not st.session_state.get('market_catalog_move_open',False)


def _render_catalog_move(cfg,matcher):
    # A controlled disclosure works on older Streamlit versions too. A native
    # expander does not expose its open state reliably across script reruns.
    opened=st.session_state.get('market_catalog_move_open',False)
    with st.container(border=True):
        st.button(('▾' if opened else '▸')+' 카테고리 변경',key='market_catalog_move_toggle',on_click=_toggle_catalog_move,use_container_width=True)
        if not opened: return
        available=[c for c in market.CATEGORIES if c in cfg['categories']]
        if not available or not cfg['options']:
            st.caption('카테고리와 저장된 상품목록이 필요합니다.'); return
        state=_catalog_edit_state(cfg)
        operations=['카테고리 이동','상품 순서 변경']
        operation_key='market_catalog_move_operation'
        current=state.get('move_operation',operations[0])
        if operation_key not in st.session_state: st.session_state[operation_key]=current
        if hasattr(st,'segmented_control'):
            operation=st.segmented_control('작업 선택',operations,label_visibility='collapsed',key=operation_key,on_change=_store_widget,args=(operation_key,state,'move_operation'))
        else:
            operation=st.radio('작업 선택',operations,horizontal=True,label_visibility='collapsed',key=operation_key,on_change=_store_widget,args=(operation_key,state,'move_operation'))
        if operation is None: return
        state['move_operation']=operation
        data=_catalog_source_note(_catalog_edit_source(cfg))
        if operation=='상품 순서 변경':
            _render_catalog_reorder(cfg,matcher,data,state,available); return
        if len(available)<2:
            st.caption('카테고리 이동에는 두 개 이상의 카테고리가 필요합니다.'); return
        _render_catalog_move_controls(cfg,matcher,data,state,available)


def _render_catalog_move_controls(cfg,matcher,data,state,available):
    current=state['filters'].get('move',available[0]); current=current if current in available else available[0]
    ck=_catalog_widget(state,'filter','move',current)
    cat=st.selectbox('현재 카테고리 선택',available,key=ck,on_change=_store_widget,args=(ck,state['filters'],'move'))
    options=sorted(cfg['options'],key=lambda r:(market.option_text(r['label']),r['category'],r['id']))
    hdr=st.columns(2); hdr[0].caption('옵션명'); hdr[1].caption('변경할 카테고리')
    for r in options:
        if r['category']!=cat: continue
        token=_choice_token(market.option_key(r)); target=state['moves'].get(token,cat)
        key=_catalog_widget(state,'moves',token,target)
        left,right=st.columns(2)
        if target!=cat: left.markdown(':green[**'+market.option_text(r['label'])+'**]')
        else: left.write(market.option_text(r['label']))
        with right:
            st.selectbox('변경할 카테고리',available,key=key,label_visibility='collapsed',on_change=_store_widget,args=(key,state['moves'],token))
    # Preserve the user's selection order across categories; selecting the
    # original category cancels that move. Final destinations are resolved together.
    by_token={_choice_token(market.option_key(r)):r for r in options}
    chosen=[(by_token[token],target,token) for token,target in state['moves'].items()
            if token in by_token and target in available and target!=by_token[token]['category']]
    entries=[(market.option_key(r),target) for r,target,_ in chosen]
    st.markdown('---')
    left,right=st.columns([3,1]); left.markdown(f'**전체 변경 예정 상품 ({len(entries)}개)**')
    right.button('변경 초기화',key='market_batch_move_clear',on_click=_clear_choices,args=(state,'moves'))
    if not chosen: st.caption('변경 예정 상품이 없습니다.')
    for r,target,token in chosen:
        left,right=st.columns([5,1]); left.write(f"{market.option_text(r['label'])} · {r['category']} → {target}")
        right.button('취소',key='market_batch_move_cancel_'+token,on_click=_cancel_move,args=(state,token))
    _catalog_batch_download(cfg,matcher,data,'move',entries)


def render_pricing(cfg,a):
    import market_pricing as mp
    raw_pricing=cfg.get('pricing',{})
    conf=mp.validate(raw_pricing); settings=conf['settings']
    migrated=[r['name'] for r in raw_pricing.get('rules',[]) if r.get('method')=='weight']
    if migrated:
        st.info('기존 지정 중량 규칙을 기본 자동 계산으로 전환했습니다: '+', '.join(migrated)+'. 판매 단위 환산 기준에 따라 추천가가 달라질 수 있습니다.')
        if st.button('전환 내용 저장',key='market_save_weight_migration'):
            cfg['pricing']=conf; _save(cfg)
    st.caption('동일 상품의 최소 판매 규격을 자동으로 선택합니다. 품절(재고 0)도 포함하며, 전시중지 상품은 아래 제외 목록에서 관리하세요. 설정 저장만으로 판매가는 변경되지 않습니다.')
    with st.form('market_pricing_settings'):
        st.markdown('#### 기본 가격책정 설정')
        c1,c2=st.columns(2)
        labels={'normal':'일반배송 계약단가 (원)','dawn':'새벽배송 계약단가 (원)','dawn_share':'새벽배송 주문 비중 (%)','recovery':'배송비 회수율 (%)','free':'무료배송 기준 (원)','minimum':'최소 판매가 (원)','round':'가격 올림 단위 (원)','pack':'상품당 소분비 (원)'}
        values={}
        for i,k in enumerate(labels):
            with (c1 if i%2==0 else c2):
                pct=k in ('dawn_share','recovery')
                values[k]=st.number_input(labels[k],min_value=1 if k in ('free','round') else 0,max_value=100 if pct else 999999990,value=mp.integer_display(settings[k]),step=1,format='%d')
                if pct and mp.dec(settings[k])!=int(mp.dec(settings[k])):
                    st.caption('기존 소수 설정은 저장 시 화면의 정수 값으로 변경됩니다.')
        if st.form_submit_button('💾 가격책정 규칙 저장',use_container_width=True):
            cfg['pricing']=mp.validate({**conf,'settings':values}); _save(cfg)
    metrics=mp.shipping_summary(settings)
    c1,c2,c3=st.columns(3)
    c1.metric('판매가 반영 배송비율',f"{metrics['rate']:.2f}%")
    c2.metric('무료배송 기준 부담액',f"{metrics['burden']:,}원")
    c3.metric('배송비 전액 회수 주문액','회수 불가' if metrics['full'] is None else f"{metrics['full']:,}원")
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
    st.caption('기본 규칙은 판매 단위 환산 및 제품별 합계 표현 규칙을 참조하여 최소 판매 규격을 선정합니다. 판매가 비율·고정가는 예외가 필요할 때만 설정하세요. 고정 판매가는 일반상품 없이도 적용됩니다.')
    items,matcher=_catalog(cfg,a)
    catalog_rows=mp.rule_catalog_rows(items,conf['rules'],matcher)
    groups=market.catalog_groups(items)
    choices={_group_label(group):group for group in groups.values()}
    # Include removed exceptions so they can be inspected or reset, without duplicating aliases.
    for rule in conf['rules']:
        if rule['method']!='proportional' and not catalog_rows.get(rule['name']):
            choices.setdefault(rule['name'],[])
    names=sorted(choices)
    left,right=st.columns([1,1],gap='large')
    with left:
        with st.container(key='market_price_search_align'):
            st.markdown('상품명 검색')
            name=st.selectbox('상품명 검색',names,index=0 if names else None,placeholder='상품명 검색 또는 선택',key='market_price_rule_name_v2',label_visibility='collapsed')
        if name:
            group=choices[name]
            existing=None; spec_error=''; u=q=None
            try:
                existing=mp.find_rule(conf['rules'],group[0]['label'],matcher) if group else next((r for r in conf['rules'] if r['name']==name),None)
                # All options linked to an existing rule must agree, including duplicate categories.
                u,q=mp.catalog_spec(catalog_rows.get(existing['name'],[]) if existing else group)
            except ValueError as e:
                spec_error=str(e)
            old=existing or {'name':(group[0]['name'] if group and not group[0]['matched'] else name),'title':'','base_qty':1,'unit':u or 'g','qty':float(q or 1),'method':'proportional','amount':float(q or 1)}
            changed=bool(existing and u is not None and existing['method']!='proportional' and (u,q)!=(old['unit'],mp.dec(old['qty'])))
            if spec_error: st.warning(spec_error)
            elif changed: st.warning(f"판매 규격 변경: {old['qty']:g}{old['unit']} → {q:g}{u}. 예외 설정값을 확인하고 상품별 규칙을 다시 저장하세요. 저장 전까지 자동 가격 변경을 보류합니다.")
            # Outside a form so changing the method immediately changes the editable field.
            # Include the saved rule and live spec in the key to reset stale widget state
            # when a rule is saved/deleted or the catalog is refreshed.
            from hashlib import sha256
            identity=sha256(json.dumps([name,old,u,str(q)],ensure_ascii=False,sort_keys=True).encode()).hexdigest()[:20]
            key='market_price_product_'+identity
            c1,c2=st.columns(2)
            with c1:
                st.text_input('장보기 적용 규격 수량',value=str(int(q)) if q is not None else '—',disabled=True,key=key+'_qty')
            with c2:
                st.text_input('장보기 적용 규격 단위',value=u or '—',disabled=True,key=key+'_unit')
            st.caption('판매 규격은 상품목록 관리에서 자동으로 가져옵니다. 예외 규격 변경 시 확인 후 다시 저장하세요.')
            st.divider()
            methods={'proportional':'기본 규칙 적용 (자동 선정)','ratio':'일반상품 판매가의 1/N','fixed':'고정 판매가'}
            method=st.selectbox('가격책정 방식',list(methods),index=list(methods).index(old['method']),format_func=lambda k:methods[k],key=key+'_method')
            if method=='proportional':
                amount=int(q) if q is not None else None
                st.caption('기본 규칙은 상품목록의 판매 규격을 자동으로 사용합니다.')
            else:
                # Do not carry a number from a different pricing method into a new exception.
                initial=max(1,mp.integer_display(old['amount'])) if method==old['method'] else None
                amount=st.number_input('예외 설정값 (나눌 수 N)' if method=='ratio' else '예외 설정값 (고정 판매가 원)',min_value=1,value=initial,step=1,format='%d',key=key+'_amount_'+method)
                if method=='fixed': st.caption('기준 일반상품이 없어도 입력한 가격을 그대로 적용합니다. 배송비 가산·반올림 없이 최소 판매가 및 옵션가 한도만 검사합니다.')
                if method==old['method'] and mp.dec(old['amount'])!=int(mp.dec(old['amount'])):
                    st.caption('기존 소수 설정은 저장 시 화면의 정수 값으로 변경됩니다.')
            ref=''
            if method=='ratio':
                ref=st.text_input('기준 일반상품번호 (선택)',value=old.get('reference_product',''),key=key+'_reference',help='공란이면 기본 규칙과 동일하게 최소 판매 규격 상품을 자동 선정합니다. 특정 일반상품을 기준으로 삼을 때만 번호를 입력하세요.').strip()
            if st.button('💾 상품별 규칙 저장',use_container_width=True,disabled=bool(spec_error) or amount is None or q is None,key=key+'_save'):
                rule={**old,'unit':u,'qty':int(q),'method':method,'amount':amount,'reference_product':ref}
                cfg['pricing']=mp.validate({**conf,'rules':[r for r in conf['rules'] if r['name']!=old['name']]+[rule]}); _save(cfg)
        else:
            st.caption('상품목록 관리에서 장보기 상품을 먼저 등록하세요.')
    with right:
        labels={'proportional':'기본 규칙 적용','ratio':'판매가 비율','fixed':'고정 판매가'}
        exceptions=[r for r in conf['rules'] if r['method']!='proportional']
        st.markdown(f'#### 등록된 예외 규칙 ({len(exceptions)}종)')
        if not exceptions:
            st.caption('등록된 예외 규칙 없음'); return
        records=[]
        for r in exceptions:
            try:
                unit,qty=mp.catalog_spec(catalog_rows.get(r['name'],[]))
                spec=f'{int(qty)}{unit}'
                status='정상' if (unit,qty)==(r['unit'],mp.dec(r['qty'])) else '설정 확인 필요'
            except ValueError as e:
                spec='—'; status=str(e)
            records.append({'상품명':r['name'],'장보기 규격':spec,'방식':labels[r['method']], '설정값':r['amount'], '기준 일반상품번호':r.get('reference_product',''), '상태':status,'선택':False})
        from hashlib import sha256
        table_key='market_price_exceptions_'+sha256(json.dumps([conf['rules'],records],ensure_ascii=False,sort_keys=True).encode()).hexdigest()[:20]
        st.caption('표에서 방식·설정값을 직접 수정하고 적용할 행을 체크한 뒤 저장 또는 삭제 버튼을 누르세요. 변경된 판매 규격은 선택한 행을 저장하면 함께 반영됩니다. 판매가 비율은 필요할 때 기준 일반상품번호를 입력하세요.')
        with st.form(table_key+'_form'):
            edited=st.data_editor(pd.DataFrame(records),hide_index=True,num_rows='fixed',use_container_width=True,key=table_key+'_editor',height=min(650,38+35*len(records)),disabled=['상품명','장보기 규격','상태'],column_config={
                '방식':st.column_config.SelectboxColumn(options=list(labels.values()),required=True),
                '설정값':st.column_config.NumberColumn(min_value=1,step=1,required=True),
                '기준 일반상품번호':st.column_config.TextColumn(help='판매가 비율 방식만 사용'),
                '선택':st.column_config.CheckboxColumn(label=' ',width='small',help='저장 또는 삭제할 행 선택')})
            c_save,c_delete=st.columns([1,1],gap='small')
            with c_save:
                save_changes=st.form_submit_button('💾 예외 규칙 변경사항 저장',use_container_width=True)
            with c_delete:
                delete_selected=st.form_submit_button('🗑️ 선택한 예외 규칙 삭제',use_container_width=True)
            st.caption('저장·삭제는 체크한 행에만 적용됩니다. 삭제하면 해당 상품은 기본 자동 계산으로 전환됩니다.')
            if save_changes or delete_selected:
                try:
                    edited_rows=edited.to_dict('records')
                    updated=mp.edit_exception_rules(conf['rules'],records,edited_rows,catalog_rows,labels,action='delete' if delete_selected else 'save')
                    if updated==conf['rules']: st.info('변경사항이 없습니다.')
                    else:
                        cfg['pricing']=mp.validate({**conf,'rules':updated}); _save(cfg)
                except (ValueError,ArithmeticError,TypeError) as e: st.error(str(e))


def _price_group_rows(results,mp):
    """One visible row per mapped product; retain every source option for export."""
    grouped={}
    for r in results:
        grouped.setdefault(mp.norm(r['name']),[]).append(r)
    def distinct(values):
        return list(dict.fromkeys(values))
    def display(values):
        vals=distinct(values)
        if len(vals)==1: return vals[0]
        return ' / '.join('—' if v is None else str(v) for v in vals)
    out=[]
    for members in grouped.values():
        labels=distinct(market.option_text(r['label']) for r in members)
        current=distinct(r['current'] for r in members)
        recommended=distinct(r['recommended'] for r in members)
        applies=distinct(r['apply'] for r in members)
        reasons=distinct(r['reason'] for r in members if r['reason'])
        status='설정 확인 필요' if any(r['status']=='설정 확인 필요' for r in members) else ('판매 제한' if any(r['status']=='판매 제한' for r in members) else ('상한선 적용' if any(r['status']=='상한선 적용' for r in members) else '정상'))
        # Never silently select one of several different recommendations or quantities.
        try: spec_conflict=len({market.spec_amount(r['label']) for r in members})>1
        except ValueError: spec_conflict=len(labels)>1
        if (spec_conflict or len(recommended)>1 or len(applies)>1) and status!='판매 제한':
            status='설정 확인 필요'
            reasons.append('중복 상품의 판매 규격 또는 가격이 다릅니다. 공통 적용가를 확인하세요.')
        apply=applies[0] if len(applies)==1 and status not in ('설정 확인 필요','판매 제한') else None
        if len(current)>1:
            reasons.append('카테고리별 현재 판매가 다름')
        rec=recommended[0] if len(recommended)==1 else None
        # Only color an unambiguous direction relative to every current price.
        color=''
        if rec is not None and all(v is not None for v in current):
            if all(rec>=v for v in current) and any(rec>v for v in current): color='#38BDF8'
            elif all(rec<=v for v in current) and any(rec<v for v in current): color='#F4A6C1'
        out.append({'members':members,'status':status,'color':color,'record':{
            '옵션명':' / '.join(labels),'현재 판매가':display(current),'추천가':display(recommended),
            '적용 판매가':apply,'옵션 추가금액':display([apply-r['base'] if apply is not None and r['base'] is not None else None for r in members]),
            '결과':status,'확인 내용':' / '.join(distinct(reasons))},
            'editor_price':apply})
    return out


def _price_display_columns(frame, columns):
    """Keep numeric columns numeric; format mixed-category strings separately."""
    config={}
    for col in columns:
        if any(isinstance(v,str) for v in frame[col]):
            def format_mixed(v):
                if pd.isna(v): return '—'
                if isinstance(v,str):
                    return ' / '.join('—' if part.strip()=='—' else f'{int(part.strip()):,d}' for part in v.split(' / '))
                return f'{int(v):,d}'
            frame[col]=frame[col].map(format_mixed)
        else:
            # Nullable integer keeps empty cells empty without converting prices to floats.
            frame[col]=pd.array(frame[col],dtype='Int64')
            config[col]=st.column_config.NumberColumn(format='%,d')
    return config


def _price_group_frame(groups):
    columns=['옵션명','현재 판매가','추천가','적용 판매가','옵션 추가금액','결과','확인 내용']
    frame=pd.DataFrame([g['record'] for g in groups],columns=columns)
    config=_price_display_columns(frame,('현재 판매가','추천가','적용 판매가','옵션 추가금액'))
    def style_row(r):
        color=groups[r.name]['color']
        return ['color: '+color if c=='추천가' and color else '' for c in frame.columns]
    return frame.style.apply(style_row,axis=1),config


def _show_price_group_frame(groups):
    styled,config=_price_group_frame(groups)
    st.dataframe(styled,hide_index=True,use_container_width=True,column_config=config)


def _price_calculation(cfg,a,rows,source,matcher,price_inputs,*,recalc=False):
    import hashlib
    import market_pricing as mp
    conf=mp.validate(cfg.get('pricing',{}))
    rule_text=a['load_rules_text']()
    expression,sale,conversion_errors=a['read_total_unit_rules'](rule_text)
    token=hashlib.sha256(json.dumps([source,conf,a['load_mapping_rules'](),cfg['categories'],cfg['options'],rule_text,'price-stock-v8'],ensure_ascii=False,sort_keys=True,default=str).encode()).hexdigest()[:20]
    cached=st.session_state.get('market_price_result')
    if recalc or not cached or cached[0]!=token:
        normal,parents=price_inputs
        results=mp.calculate(rows,normal,parents,conf,matcher,catalog=cfg['options'],expression=expression,sale=sale,conversion_errors=conversion_errors)
        cached=(token,results); st.session_state['market_price_result']=cached
    results=[dict(r) for r in cached[1]]
    groups=_price_group_rows(results,mp)
    # The grouped display and all export paths must use the same fail-closed state.
    for group in groups:
        if group['status']=='설정 확인 필요':
            for r in group['members']:
                if r['status']!='판매 제한':
                    r.update(apply=None,status='설정 확인 필요',reason=r['reason'] or group['record']['확인 내용'])
    issues=[g for g in groups if g['status']=='설정 확인 필요']
    with st.expander(f'⚠️ 설정 확인 필요 상품 ({len(issues)}개)',expanded=False):
        if issues:
            _show_price_group_frame(issues)
            st.caption('구체적인 원인은 확인 내용 열을 참조하세요. 가격책정 규칙 또는 판매 단위 환산 규칙을 저장한 후 다시 계산하면 됩니다.')
        else:
            st.caption('설정 확인이 필요한 상품이 없습니다.')
    # No editor state is consulted: the final validated calculation is authoritative.
    prices=market_sales.automatic_prices(results)
    colors=market_sales.applied_price_colors(results,prices)
    return results,prices,colors,token


def _reference_option_frame(results, normal):
    """Display the exact selected SKU, never independently choose a new reference."""
    import market_pricing as mp
    normal_by_id={str(r['product']):r for r in normal}
    records=[]
    seen=set()
    for r in results:
        label=market.option_text(r['label'])
        ref_id=str(r.get('reference_id') or r.get('stock_reference_id') or '')
        normal_row=normal_by_id.get(ref_id,{}) if ref_id else {}
        title=r.get('reference') or normal_row.get('title') or ''
        spec=r.get('reference_spec') or ''
        # Fixed-price calculations only return stock_reference_id. Read the
        # sale spec from that same SKU, without running selection again.
        if ref_id and title and not spec:
            try:
                unit,qty,ranged=mp.sale_spec(title)
                if not ranged: spec=f'{qty:f}{unit}'
            except (ValueError,ArithmeticError,TypeError):
                pass
        # Merge identical duplicate-category options, not conflicting references.
        key=(label,ref_id,title,spec)
        if key in seen: continue
        seen.add(key)
        records.append({'옵션명':label,'상품명':title or '—','중량':spec or '—','상품번호':ref_id or '—'})
    records.sort(key=lambda r:(r['옵션명'].casefold(),r['상품번호'],r['상품명'],r['중량']))
    return pd.DataFrame(records,columns=['옵션명','상품명','중량','상품번호'])


def _show_reference_options(results, normal):
    with st.expander('옵션별 기준 일반상품',expanded=False):
        frame=_reference_option_frame(results,normal)
        st.dataframe(frame,hide_index=True,use_container_width=True,height=min(850,38+35*len(frame)))
        st.caption('고정 판매가는 가격 계산에 기준 상품이 필요하지 않으므로, 참고용 일반상품만 표시하며 재고 자동 0/100 설정에는 사용하지 않습니다. 기준 상품 미선정은 —로 표시합니다. 중량은 실제 판매 규격(통·개·봉 등 포함)입니다.')


def _discard_sales_draft():
    st.session_state.pop('market_sales_draft',None)
    st.session_state.pop('market_sales_edit_error',None)
    st.session_state['market_sales_edit_revision']=st.session_state.get('market_sales_edit_revision',0)+1


def _sales_has_draft():
    return st.session_state.get('market_sales_draft') is not None


def _reset_sales_overrides(*, keep_prices=False):
    _discard_sales_draft()
    for key in ('market_sales_overrides','market_sales_edit_error'):
        st.session_state.pop(key,None)
    if not keep_prices:
        for key in ('market_sales_override_source','market_sales_price_overrides'):
            st.session_state.pop(key,None)


def _manual_upload_changed():
    _reset_sales_overrides()
    st.session_state.pop('market_manual_force_zero_source',None)
    st.session_state.pop('market_excel_auto_blocked_source',None)
    f=st.session_state.get('market_stock_xlsx')
    if f is None: st.session_state.pop('market_stock_file_bytes',None)
    else:
        st.session_state['market_stock_file_bytes']=f.getvalue()
        st.session_state['market_template_sales_explicit']=True
    st.session_state.pop('market_price_result',None)


def _read_manual_upload(data,cfg):
    import market_pricing as mp
    wb=load_workbook(io.BytesIO(data))
    try:
        ws=wb.active
        header=next((r for r in range(1,min(ws.max_row,15)+1) if '옵션번호' in [c.value for c in ws[r]] and '상품번호' in [c.value for c in ws[r]]),None)
        if header is None: raise ValueError('상품번호/옵션번호 열을 찾을 수 없습니다.')
        rows,_=market.excel_options(ws,header,cfg)
        market_sales.excel_prices(ws,header,rows)
        price_inputs=mp.read_prices(ws,header,cfg)
        return rows,header,price_inputs
    finally: wb.close()


def _sync_sales_catalog(cfg,rows,matcher,source):
    preview=market.preview_catalog(cfg,rows,matcher)
    events=preview['replace_events']
    # Compare identities/content only; never reorder saved or displayed rows.
    saved=sorted(market.catalog_snapshot(cfg['options']),key=market.option_key)
    incoming=sorted(market.catalog_snapshot(preview['incoming']),key=market.option_key)
    if saved==incoming: return True
    st.markdown('#### 상품목록 변경사항 미리보기')
    st.warning('저장된 상품목록과 최신 엑셀의 옵션 정보가 다릅니다. 상품목록을 업데이트한 후 가격을 계산하세요.')
    if events: _catalog_change_table(events)
    else: st.caption('옵션 원문 변경 — 최신 엑셀 기준으로 저장합니다.')
    if preview['missing_categories']:
        st.error('누락 카테고리가 있습니다. 전체 수정양식을 다시 업로드하세요.'); return False
    st.caption('전체 수정양식의 옵션 목록으로 교체합니다. 가격책정 예외 규칙은 자동 변경하지 않습니다.')
    confirmed=True
    if preview['omitted']:
        confirmed=st.checkbox(f"누락된 기존 옵션번호 {len(preview['omitted'])}개를 상품목록에서 제거하는 것을 확인했습니다.",key='market_sales_sync_missing_'+source+preview['state'][:12])
    if st.button('상품목록 업데이트 및 가격 재계산',disabled=not confirmed,key='market_sales_sync_'+source+preview['state'][:12],use_container_width=True):
        try:
            latest=market.load_config()
            new=market.replace_catalog(latest,preview['incoming'],'판매상품 관리(수동)',matcher,keep_missing=False,expected_state=preview['state'])
            market.save_config(new)
            st.session_state['market_recent_notice']=new['catalog_updated_at']
            st.session_state['market_catalog_feedback']='판매상품 관리에서 상품목록 저장 완료'
            st.session_state.pop('market_catalog_pending',None)
            st.session_state.pop('market_live_stock',None)
            st.session_state.pop('market_price_result',None)
            st.session_state['market_stock_revision']=st.session_state.get('market_stock_revision',0)+1
            st.rerun()
        except Exception as e: st.error('상품목록 저장 실패: '+str(e))
    return False


def _sales_frame(selected,matcher,prices=None,results=None,stocks=None,shortages=None,overrides=None,price_overrides=None):
    mapped=market.catalog_items({'options':selected},matcher)
    records=[]
    for r in mapped:
        key=market_sales.option_identity(r); calc=(results or {}).get(key,{})
        status=calc.get('status','')
        extra=market_sales.effective_extra(r,calc,prices or {})
        display_status=status if status in ('설정 확인 필요','판매 제한','상한선 적용') else ''
        if status=='정상' and calc.get('method')=='fixed': display_status='고정 판매가'
        elif status in ('정상','상한선 적용') and key in (shortages or set()):
            display_status='기준 재고 부족'
        if key in (overrides or {}):
            display_status=' · '.join(v for v in (display_status,'직접 수정') if v)
        if key in (price_overrides or {}):
            display_status=' · '.join(v for v in (display_status,'가격 직접 수정') if v)
        records.append({'옵션명':r['label'],'추가금액':extra,'현재 재고':r['stock'],'변경 재고':(stocks or {}).get(key,0 if status=='판매 제한' else r['stock']),**({'상태':display_status} if results is not None else {})})
    return pd.DataFrame(records)


def _sales_grid_frame(df,selected,managed,tooltips,*,force_zero=False):
    """Hidden display metadata is never used to write Excel or calculate stock."""
    frame=df.copy()
    keys=[market_sales.option_identity(r) for r in selected]
    frame['_row_id']=[str(r['product'])+':'+str(r['id']) for r in selected]
    frame['_managed']=[bool(managed.get(k,False)) for k in keys]
    frame['_old_extra']=[int(r['price']) for r in selected]
    frame['_stock_warning']=[bool(force_zero or str(v).split(' · ')[0] in ('판매 제한','기준 재고 부족')) for v in df['상태']]
    frame['_tooltip']=[tooltips.get(k,'') for k in keys]
    return frame


def _sales_grid_edits(original,returned):
    """Compare by stable option ID, not the grid's current sorting or row index."""
    if returned is None: return {}
    if not isinstance(returned,pd.DataFrame): returned=pd.DataFrame(returned)
    required=['_row_id','추가금액','변경 재고']
    if any(c not in returned for c in required): raise ValueError('표의 수정 데이터 형식 오류')
    ids=returned['_row_id'].astype(str)
    if ids.duplicated().any() or set(ids)!=set(original['_row_id']):
        raise ValueError('표의 상품 연결 정보가 변경되었습니다.')
    lookup=returned.assign(_row_id=ids).set_index('_row_id')
    edits={}
    for i,(_,row) in enumerate(original.iterrows()):
        updated=lookup.loc[row['_row_id']]
        fields={}
        for field in required[1:]:
            value=market_sales.integer(updated[field],field,-99999999 if field=='추가금액' else 0)
            if value!=int(row[field]): fields[field]=value
        if fields: edits[i]=fields
    return edits


def _show_sales_grid(frame,widget_key,*,force_zero=False):
    from st_aggrid import AgGrid, JsCode, GridUpdateMode, DataReturnMode
    # JsCode is fixed application code; workbook text enters via textContent only.
    tooltip=JsCode("""class StockTooltip {
      init(params) {
        const root=document.createElement('div'); this.root=root;
        Object.assign(root.style,{background:'#fff',color:'#262730',border:'1px solid #d6d9df',borderRadius:'7px',padding:'9px 12px',boxShadow:'0 3px 12px #0002',fontSize:'12px',minWidth:'150px',maxWidth:'320px',maxHeight:'300px',overflow:'auto',whiteSpace:'normal'});
        const head=document.createElement('div'); head.textContent='일반상품 현재 재고'; head.style.fontWeight='700'; root.appendChild(head);
        const sub=document.createElement('div'); sub.textContent='불러온 엑셀 기준'; Object.assign(sub.style,{color:'#737783',fontSize:'11px',margin:'3px 0 7px'}); root.appendChild(sub);
        let data; try {data=JSON.parse(params.value);} catch(e){data={message:'재고 확인 필요',items:[]};}
        if (data.message) {const msg=document.createElement('div'); msg.textContent=data.message; root.appendChild(msg);}
        for (const item of (data.items||[])) {
          const line=document.createElement('div'); Object.assign(line.style,{display:'flex',justifyContent:'space-between',gap:'12px',borderTop:'1px solid #eceef1',padding:'5px 0'});
          const name=document.createElement('span'); name.textContent=item.title; name.style.overflowWrap='anywhere';
          const qty=document.createElement('span'); qty.textContent=item.stock==null?'확인 불가':Number(item.stock).toLocaleString('ko-KR')+'개'; Object.assign(qty.style,{fontWeight:'600',whiteSpace:'nowrap'});
          line.append(name,qty); root.appendChild(line);
        }
      }
      getGui(){return this.root;}
    }""")
    fmt=JsCode("""function(p){return p.value==null?'':Number(p.value).toLocaleString('ko-KR');}""")
    parser=JsCode("""function(p){const s=String(p.newValue==null?'':p.newValue).trim().replace(/,/g,''); if (!/^-?[0-9]+$/.test(s)) return p.oldValue; const n=Number(s); if(!Number.isSafeInteger(n)||n>99999999||n<(p.colDef.field==='추가금액'?-99999999:0)) return p.oldValue; return n;}""")
    name_style=JsCode("""function(p){return p.data._managed?{color:'#16A34A',fontWeight:'700',cursor:'help'}:{color:'inherit',fontWeight:'400',cursor:'default'};}""")
    price_style=JsCode("""function(p){const n=Number(p.value),old=Number(p.data._old_extra);return {textAlign:'right',color:n>old?'#38BDF8':n<old?'#F4A6C1':'inherit',fontWeight:n!==old?'700':'400'};}""")
    current_style=JsCode("""function(p){const low=p.data._managed&&p.value!=null&&Number(p.value)<=3;return {textAlign:'right',color:low?'#EA580C':'inherit',fontWeight:low?'700':'400'};}""")
    changed_style=JsCode("""function(p){return {textAlign:'right',color:p.data._stock_warning?'#DC2626':'inherit',fontWeight:p.data._stock_warning?'700':'400'};}""")
    number={'cellDataType':False,'valueFormatter':fmt,'type':'numericColumn'}
    editable={**number,'editable':True,'cellEditor':'agTextCellEditor','valueParser':parser}
    columns=[
        {'field':'옵션명','flex':2,'minWidth':115,'cellStyle':name_style,'tooltipValueGetter':JsCode("function(p){return p.data._managed?p.data._tooltip:null;}"),'tooltipComponent':tooltip},
        {'field':'추가금액','width':76,'minWidth':70,**editable,'cellStyle':price_style},
        {'field':'현재 재고','width':72,'minWidth':65,**number,'cellStyle':current_style},
        {'field':'변경 재고','width':72,'minWidth':65,**editable,'editable':not force_zero,'cellStyle':changed_style},
        {'field':'상태','flex':1,'minWidth':100},
    ]
    columns.extend({'field':c,'hide':True,'lockVisible':True,'suppressColumnsToolPanel':True} for c in frame.columns if c.startswith('_'))
    options={'columnDefs':columns,'defaultColDef':{'editable':False,'resizable':True,'sortable':True,'suppressMovable':True,'suppressHeaderMenuButton':True},'getRowId':JsCode('function(p){return p.data._row_id;}'),'rowHeight':35,'headerHeight':35,'tooltipShowDelay':0,'tooltipHideDelay':60000,'tooltipMouseTrack':False,'stopEditingWhenCellsLoseFocus':True,'suppressContextMenu':True,'animateRows':False}
    return AgGrid(frame,gridOptions=options,height=min(850,38+35*len(frame)),theme='streamlit',key=widget_key,update_mode=GridUpdateMode.VALUE_CHANGED,update_on=['cellValueChanged'],data_return_mode=DataReturnMode.AS_INPUT,allow_unsafe_jscode=True,enable_enterprise_modules=False,try_to_convert_back_to_original_types=False)


def _render_sales_calculation(cfg,a,rows,source,matcher,price_inputs,*,recalc=False,force_zero=False):
    results,prices,colors,token=_price_calculation(cfg,a,rows,source,matcher,price_inputs,recalc=recalc)
    by_key={market_sales.option_identity(r):r for r in results}
    normal,_=price_inputs
    _show_reference_options(results,normal)
    try: bulk_products=market_sales.load_bulk_products()
    except ValueError as e:
        bulk_products=None; st.warning(str(e))
    if normal and all(r.get('stock') is None for r in normal):
        st.warning('일반상품 재고수량을 확인할 수 없어 자동 재고 0/100 설정을 건너뜁니다.')
    # Read the saved bulk product list on every render, independent of price caching.
    managed=market_sales.bulk_membership(rows,results,normal,bulk_products,matcher)
    automatic,shortages=market_sales.automatic_stock_plan(rows,results,normal,bulk_products,matcher,managed=managed)
    if not rows: raise ValueError('등록된 옵션이 없습니다.')
    if st.session_state.get('market_sales_override_source')!=source:
        _reset_sales_overrides()
        st.session_state['market_sales_override_source']=source
    saved_stocks=market_sales.validate_stock_overrides(st.session_state.get('market_sales_overrides',{}),by_key)
    saved_prices=market_sales.validate_price_overrides(st.session_state.get('market_sales_price_overrides',{}),by_key)
    draft=st.session_state.get('market_sales_draft')
    # Draft values are independent of the widget and never enter an export.
    # If settings change, revalidate on save rather than silently committing.
    overrides,price_overrides=(dict(draft[0]),dict(draft[1])) if draft is not None else (dict(saved_stocks),dict(saved_prices))
    base_prices=prices
    try:
        overrides=market_sales.validate_stock_overrides(overrides,by_key)
        prices=market_sales.effective_prices(base_prices,by_key,price_overrides)
    except ValueError as exc:
        st.warning('변경된 설정으로 미저장 수정값을 적용할 수 없습니다: '+str(exc))
        if st.button('수정 취소',key='market_sales_invalid_draft_cancel'):
            _discard_sales_draft(); st.rerun()
        return results,base_prices,{},token,saved_stocks,saved_prices,True
    colors=market_sales.applied_price_colors(results,prices,price_overrides)
    if saved_prices and st.button('직접 수정 가격 초기화',key='market_sales_clear_prices',disabled=_sales_has_draft()):
        st.session_state.pop('market_sales_price_overrides',None)
        st.session_state.pop('market_sales_edit_error',None)
        st.session_state['market_sales_edit_revision']=st.session_state.get('market_sales_edit_revision',0)+1
        st.rerun()
    stocks={market_sales.option_identity(r):market_sales.effective_stock(r,by_key[market_sales.option_identity(r)],automatic,overrides,force_zero=force_zero) for r in rows}
    if force_zero:
        st.warning('모든 재고 0 적용 중: 변경 재고 전체를 0으로 설정합니다. 추가금액은 계속 수정할 수 있습니다. 가격 재계산을 누르면 자동 재고 설정 및 재고 직접 수정이 다시 가능합니다. 수정양식 다운로드 후 판매자센터에 업로드해야 실제 반영됩니다.')
    st.caption('초록색 굵은 옵션명: 재고일괄변경 등록 품목. 미등록 품목은 기준 일반상품 재고 21 이상이면 100, 20 이하이면 0으로 설정합니다. 고정 판매가는 현재 장보기 재고를 유지합니다.')
    st.caption('추가금액과 변경 재고를 정수로 직접 수정할 수 있습니다. 수정사항 저장을 눌러야 반영되며, 저장된 직접 수정값은 가격 재계산 후에도 유지됩니다. 추가금액 숫자: 인상 하늘색 · 인하 연분홍색. 등록 품목 현재 재고 3개 이하: 주황색. 초록색 옵션명에 마우스를 올리면 일반상품 재고(불러온 엑셀 기준)를 확인할 수 있습니다.')
    st.caption('판매 제한·기준 재고 부족은 상태란에서 확인하세요. 직접 가격을 수정해도 판매 제한 및 자동 재고 설정은 그대로 유지됩니다.')
    if st.session_state.get('market_sales_edit_error'):
        st.error('직접 수정 실패: '+st.session_state['market_sales_edit_error']+' (이전 금액·수량 유지)')
    if bulk_products is None:
        st.caption('재고일괄변경 목록을 확인할 수 없어 등록 품목 색상 표시도 건너뜁니다.')
    import hashlib
    tooltips=market_sales.normal_stock_tooltips(rows,results,normal,matcher,managed)
    pending=[]; grid_error=None
    for c,col in zip(market.CATEGORIES,st.columns(3)):
        with col:
            selected=[r for r in rows if r['category']==c]
            st.markdown(f'**{c}** ({len(selected)}개)')
            if not selected: st.caption('등록된 옵션 없음'); continue
            df=_sales_frame(selected,matcher,prices,by_key,stocks,shortages,{} if force_zero else overrides,price_overrides)
            keys=[market_sales.option_identity(r) for r in selected]
            rev=st.session_state.get('market_sales_edit_revision',0)
            frame=_sales_grid_frame(df,selected,managed,tooltips,force_zero=force_zero)
            signature=hashlib.sha256(json.dumps([source,token,c,keys,frame.to_dict('records'),rev,force_zero],ensure_ascii=False,default=str).encode()).hexdigest()[:24]
            widget_key='market_sales_stock_grid_'+signature
            response=_show_sales_grid(frame,widget_key,force_zero=force_zero)
            try:
                edits=_sales_grid_edits(frame,response.data)
                if edits: pending.append((keys,edits))
            except (ValueError,TypeError,KeyError) as exc:
                grid_error=str(exc)
    # Stage edits from all three grids atomically. Rerendering a draft must
    # not mutate the saved overrides used for Excel export.
    if pending or grid_error:
        try:
            if grid_error: raise ValueError(grid_error)
            new_stocks=dict(overrides); new_prices=dict(price_overrides)
            for keys,edits in pending:
                new_stocks,new_prices=market_sales.apply_sales_editor_changes(new_stocks,new_prices,edits,keys,automatic,by_key,force_zero=force_zero)
            overrides,price_overrides=new_stocks,new_prices
            if (new_stocks,new_prices)!=(saved_stocks,saved_prices):
                st.session_state['market_sales_draft']=(new_stocks,new_prices)
            else:
                st.session_state.pop('market_sales_draft',None)
            st.session_state.pop('market_sales_edit_error',None)
        except (ValueError,TypeError,KeyError) as exc:
            st.session_state['market_sales_edit_error']=str(exc)
            grid_error=str(exc)
        st.session_state['market_sales_edit_revision']=st.session_state.get('market_sales_edit_revision',0)+1
    dirty=_sales_has_draft()
    if dirty: st.warning('저장하지 않은 수정사항이 있습니다. 저장 또는 취소 후 수정엑셀을 다운로드하세요.')
    else: st.caption('저장하지 않은 수정사항이 없습니다.')
    c1,c2=st.columns(2,gap='small')
    cancel=c1.button('수정 취소',key='market_sales_cancel_draft',disabled=not (dirty or grid_error),use_container_width=True)
    save=c2.button('수정사항 저장',key='market_sales_save_draft',disabled=not dirty or bool(grid_error),type='primary',use_container_width=True)
    if cancel:
        _discard_sales_draft(); st.rerun()
    if save and dirty and not grid_error:
        # Validate the complete draft before either saved map is changed.
        checked_stocks=market_sales.validate_stock_overrides(overrides,by_key)
        checked_prices=market_sales.validate_price_overrides(price_overrides,by_key)
        st.session_state['market_sales_overrides']=checked_stocks
        st.session_state['market_sales_price_overrides']=checked_prices
        _discard_sales_draft()
        st.session_state['market_sales_saved_notice']=True
        st.rerun()
    if pending or grid_error: st.rerun()
    if st.session_state.pop('market_sales_saved_notice',False):
        st.success('수정사항 저장 완료. 수정엑셀 다운로드 후 판매자센터에 업로드하세요.')
    # Explicitly return saved state only. The caller blocks export while dirty.
    saved_effective_prices=market_sales.effective_prices(base_prices,by_key,saved_prices)
    saved_effective_stocks={market_sales.option_identity(r):market_sales.effective_stock(r,by_key[market_sales.option_identity(r)],automatic,saved_stocks,force_zero=force_zero) for r in rows}
    return results,saved_effective_prices,saved_effective_stocks,token,saved_stocks,saved_prices,dirty


def render_manual_stock(cfg,a):
    import hashlib
    st.subheader('엑셀 파일 불러오기')
    f=st.file_uploader('스마트스토어 전체 상품 수정양식 엑셀(.xlsx)을 업로드하세요',type=['xlsx'],key='market_stock_xlsx',on_change=_manual_upload_changed)
    # Widget values may be cleaned up when switching pages; keep the original bytes
    # separately so saving exception/conversion rules never requires re-upload.
    if f is not None: st.session_state['market_stock_file_bytes']=f.getvalue()
    data=st.session_state.get('market_stock_file_bytes')
    if not data: return
    source=hashlib.sha256(data).hexdigest()[:20]
    st.caption('현재 엑셀을 유지합니다. 다른 설정 화면에서 저장하고 돌아와도 재업로드할 필요가 없습니다.')
    # Avoid discarding pending edits via bulk actions. New uploads still reset them.
    has_draft=_sales_has_draft() and st.session_state.get('market_sales_override_source')==source
    # Content-width buttons stay adjacent, independent of the page width.
    try:
        actions=st.container(horizontal=True,gap='small')
    except TypeError:  # Older Streamlit installations lack horizontal containers.
        actions=st.container(key='market_sales_actions')
        with actions:
            st.markdown('<style>.st-key-market_sales_actions [data-testid="stHorizontalBlock"] > div {flex:0 0 auto !important;width:auto !important;min-width:0 !important;}</style>',unsafe_allow_html=True)
            c_zero,c_recalc=st.columns(2,gap='small')
            with c_zero:
                zero=st.button('모든 재고 0',key='market_manual_all_zero',disabled=has_draft)
            with c_recalc:
                recalc=st.button('가격 재계산',key='market_price_calculate',disabled=has_draft)
    else:
        with actions:
            zero=st.button('모든 재고 0',key='market_manual_all_zero',disabled=has_draft)
            recalc=st.button('가격 재계산',key='market_price_calculate',disabled=has_draft)
    if recalc:
        st.session_state.pop('market_manual_force_zero_source',None)
    if zero:
        _reset_sales_overrides(keep_prices=True)
        st.session_state['market_manual_force_zero_source']=source
    force_zero=st.session_state.get('market_manual_force_zero_source')==source
    rows,header,price_inputs=_read_manual_upload(data,cfg)
    try:
        _remember_catalog_template(data,cfg,force=st.session_state.pop('market_template_sales_explicit',False))
    except (ValueError,OSError) as e:
        st.caption('상품 추가·카테고리 변경용 수정양식 저장 실패: '+str(e))
    matcher=a['build_mapping_matcher'](a['load_mapping_rules']())
    if not _sync_sales_catalog(cfg,rows,matcher,source): return
    results,prices,stocks,token,overrides,price_overrides,dirty=_render_sales_calculation(cfg,a,rows,source,matcher,price_inputs,recalc=recalc,force_zero=force_zero)
    if dirty:
        st.download_button('⬇️ 가격·재고 통합 수정양식 다운로드',b'','천원의장보기_가격재고수정.xlsx','application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',key='market_combined_dl_pending',disabled=True,use_container_width=True)
        return
    by_key={market_sales.option_identity(r):r for r in results}
    changes=[]
    for r in rows:
        k=market_sales.option_identity(r); calc=by_key[k]; status=calc['status']
        extra=market_sales.effective_extra(r,calc,prices)
        stock=stocks[k]
        if extra!=r['price'] or stock!=r['stock']:
            changes.append({'카테고리':r['category'],'옵션명':r['label'],'기존 추가금액':r['price'],'변경 추가금액':extra,'현재 재고':r['stock'],'변경 재고':stock})
    if not changes: st.caption('변경할 가격 또는 재고가 없습니다.'); return
    if any(r['status']=='설정 확인 필요' and market_sales.option_identity(r) not in price_overrides for r in results):
        st.warning('설정 확인 필요 상품이 남아 있습니다. 가격을 직접 수정하지 않은 해당 옵션은 기존 가격을 유지하고 재고만 0으로 반영합니다.' if force_zero else '설정 확인 필요 상품이 남아 있습니다. 가격을 직접 수정하지 않은 해당 옵션은 기존 가격을 유지하며, 직접 수정한 재고만 변경합니다.')
    if not force_zero and any(by_key[k]['status']=='판매 제한' and v>0 for k,v in overrides.items()):
        st.warning('판매 제한 상품의 재고를 직접 0보다 크게 수정했습니다. 표에 표시된 가격으로 판매될 수 있으니 실제 판매 가능 여부를 확인하세요.')
    fingerprint=hashlib.sha256(json.dumps([token,force_zero,changes,sorted(overrides.items()),sorted(price_overrides.items())],ensure_ascii=False,sort_keys=True).encode()).hexdigest()[:20]
    checked=st.checkbox('가격·재고 변경사항과 실제 재고를 확인했습니다.',key='market_combined_confirm_'+fingerprint)
    payload=b''
    # Export only; no Naver write requests from this page.
    wb=load_workbook(io.BytesIO(data))
    try:
        market_sales.export_price_stock(wb.active,header,rows,results,prices,stocks,force_zero=force_zero,manual_overrides=overrides,manual_price_overrides=price_overrides)
        out=io.BytesIO(); wb.save(out); payload=out.getvalue()
    except ValueError as e: st.warning(str(e))
    finally: wb.close()
    # Protect any workbook left over from an uncertain V4 write. A fresh upload clears this legacy marker.
    blocked=st.session_state.get('market_excel_auto_blocked_source')==source
    if blocked: st.warning('이전 자동 반영을 시도했던 엑셀입니다. 실제 네이버 반영 결과를 확인하고 최신 수정양식을 다시 업로드하세요.')
    st.caption('수정양식 다운로드 후 네이버 판매자센터에 직접 업로드하세요.')
    st.download_button('⬇️ 가격·재고 통합 수정양식 다운로드',payload,'천원의장보기_가격재고수정.xlsx','application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',key='market_combined_dl_'+fingerprint,disabled=not (checked and payload and not blocked),use_container_width=True)


def render_stock(cfg,a):
    st.caption('장보기 판매 옵션 및 재고를 관리합니다. 일반상품은 변경하지 않습니다.')
    if not cfg['categories']:
        st.info('상품목록 관리에서 카테고리 상품번호를 먼저 저장하세요.'); return
    if st.session_state.pop('market_manual_reset_upload',False):
        st.session_state.pop('market_manual_force_zero_source',None)
        st.session_state.pop('market_stock_xlsx',None)
    for key in ('market_stock_input_mode','market_live_stock','market_auto_price_inputs','market_auto_force_zero_source'):
        st.session_state.pop(key,None)
    render_manual_stock(cfg,a)


def render_backup(cfg):
    st.caption('Render 영구 저장소의 장보기 설정만 백업합니다. 자동배분 규칙은 재고일괄변경의 설정(JSON) 백업에 포함됩니다.')
    st.download_button('장보기 설정 백업',json.dumps(cfg,ensure_ascii=False,indent=2).encode(),'market_v1.json','application/json')
    f=st.file_uploader('장보기 설정 복원',type=['json'],key='market_backup_upload')
    if f and st.button('복원 적용'):
        _save(market.validate_config(json.loads(f.getvalue().decode('utf-8'))),catalog=True)
