"""Server-side integration only. No key is passed to the user's browser."""
import hashlib
import os
import uuid
from decimal import Decimal, ROUND_HALF_UP
from datetime import datetime
from zoneinfo import ZoneInfo
import requests

URL = os.getenv("INVENTORY_API_URL","").strip().rstrip("/")
TOKEN = os.getenv("STOCK_API_TOKEN","").strip()
ENABLED = bool(URL or TOKEN)

def api(route, body=None):
    if not URL.startswith("https://") or len(TOKEN)<32:
        raise ValueError("INVENTORY_API_URL 및 STOCK_API_TOKEN을 확인하세요.")
    headers={"Authorization":"Bearer "+TOKEN,"X-Farm":"1"}
    if route == "unit-rules":
        headers["X-Unit-Rules"] = "2"
    try:
        r=requests.request("GET" if body is None else "POST", URL+"/api/"+route,
                           json=body,headers=headers,timeout=(3,6) if route=="unit-rules" else (6,35),allow_redirects=False)
        result=r.json()
    except (requests.RequestException,ValueError):
        raise RuntimeError("응답 미확인 · 재고 앱의 변경 이력을 확인하세요.") from None
    if r.status_code!=200 or not isinstance(result,dict):
        raise ValueError(result.get("error","연결 설정을 확인하세요.") if isinstance(result,dict) else "응답 형식을 확인하세요.")
    return result

def build_lines(details):
    result=[]
    for r in details:
        n=Decimal(str(r["등록 수량"]))
        if not n.is_finite() or n<0:
            raise ValueError("환산 수량을 확인하세요.")
        value=n.quantize(Decimal("0.00000001"),rounding=ROUND_HALF_UP)
        if n and not value:
            raise ValueError("환산량이 너무 작습니다.")
        result.append(dict(name=str(r["상품명"]).strip(),unit=str(r["최종 단위"]),qty=format(value,"f")))
    return result

def transmit(st,body):
    st.session_state["farm_pending"]=body
    try:
        result=api("register",body)
    except ValueError as e:
        st.session_state.pop("farm_pending",None)
        st.error(str(e))
        return
    except RuntimeError as e:
        st.error(str(e)+" 기존 요청 재확인을 사용하세요.")
        return
    st.session_state.pop("farm_pending",None)
    st.session_state["show_register_panel"]=False
    st.success(("기존 등록 확인" if result.get("duplicate") else "주문 등록 완료")+
               " · "+body["date"]+" "+str(body["w"]+1)+"차 · 구글시트 상태는 재고관리에서 확인하세요.")

def registration(st,summary,target,add):
    if summary.attrs.get("rulesStale"):
        st.warning("매입관리의 최신 환산규칙을 확인한 뒤 등록하세요.")
        return
    if st.session_state.get("farm_pending"):
        p=st.session_state["farm_pending"]
        st.warning(f"결과 미확인 · {p['date']} {p['w']+1}차 / {p['requestId'][:10]}")
        if st.button("기존 요청 재확인",key="farm_retry"):
            transmit(st,p)
        return
    try:
        d=api("stock")
        if not d["active"]:
            st.warning("재고 앱에서 기초재고 설정 후 시작하세요.")
            return
        lines=build_lines(summary.attrs["unit_total_details"])
        w=["1차","2차","3차"].index(target)
        aliases={r["alias"].strip().lower():r for r in d["rows"]}
        source=st.session_state.get("farm_file_id","")
        if not source:
            st.warning("주문 원본을 다시 업로드하세요.")
            return
        today=datetime.now(ZoneInfo("Asia/Seoul")).date().isoformat()
        if d["date"]!=today:
            st.warning(f"한국 날짜 {today} · 재고 작업일 {d['date']} · {d['date']}에 등록됩니다.")
        if d["blockers"]:
            st.warning(" / ".join(d["blockers"]))
        excluded=[x["name"] for x in lines if x["name"].lower() not in aliases]
        matches={x["name"].lower():x for x in lines if x["name"].lower() in aliases}
        if not matches:
            st.error("등록 대상이 없습니다. 재고 앱의 stock 이름을 확인하세요.")
            return
        repeat=source in d.get("sources",[])
        if repeat:
            st.warning("이 작업일에 같은 파일로 이미 등록했습니다. 추가 등록 여부를 확인하세요.")
        body=dict(date=d["date"],version=d["version"],w=w,add=bool(add),lines=lines,source=source,
                  exclude=bool(excluded),repeat=repeat)
        if summary.attrs.get("rulesVersion"):
            # This is the actual calculation's version, not a newly fetched one.
            body["rulesVersion"]=summary.attrs["rulesVersion"]
        tag=hashlib.sha256(repr(body).encode()).hexdigest()[:20]
        colR1, colR2 = st.columns([1, 3])
        with colR1:
            do_reg = st.button("✅ 등록", use_container_width=True, key="do_register_btn")
        with colR2:
            st.caption("※ 재고관리 표에 **이미 존재하는 상품명만** 등록됩니다. (없는 상품은 제외)")

        if not do_reg:
            st.session_state["farm_seen"]=tag
            return
        if st.session_state.get("farm_seen")!=tag:
            st.session_state["farm_seen"]=tag
            st.error("작업일, 재고 또는 환산규칙이 변경되었습니다. 확인 후 다시 등록하세요.")
            return
        st.session_state.pop("farm_seen",None)
        body["requestId"]=uuid.uuid4().hex
        transmit(st,body)
    except (RuntimeError,ValueError,ArithmeticError) as e:
        st.error(str(e))

def inventory_page(st,pd,excel):
    st.title("재고관리")
    st.link_button("재고 수정 · 변경 이력 · 마감",URL)
    st.button("새로고침",key="farm_reload")
    try:
        d=api("stock")
        if not d["active"]:
            st.info("재고 앱에서 먼저 설정을 완료하세요.")
            return
        st.caption(d["date"]+" · 재고 서버 기준 · 실사 조정 포함")
        for row in d["sheet"]:
            st.warning(row["id"][:10]+" "+str(int(row["id"][-1])+1)+"차 · "+(row["problem"] or "시트 전송 대기"))
        for msg in d["blockers"]:
            st.warning(msg)
        rows=[{"상품명":x["name"],"재고":x["opening"],"입고":x["incoming"],
               "보유수량":round(x["opening"]+x["incoming"],8),
               **{str(i+1)+"차":v for i,v in enumerate(x["waves"])},
               "주문수량":x["ordered"],"남은수량":x["remaining"]} for x in d["rows"]]
        frame=pd.DataFrame(rows).sort_values("상품명")
        st.dataframe(frame,hide_index=True,use_container_width=True)
        st.download_button("재고표 엑셀 다운로드",excel(frame),file_name="재고_"+d["date"]+".xlsx")
    except (RuntimeError,ValueError) as e:
        st.error(str(e))
