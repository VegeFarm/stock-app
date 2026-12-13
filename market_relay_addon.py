"""Mac mini FastAPI relay extension (not imported by Streamlit).
Install on the existing relay and call install_market_routes(app, token_provider, shared_token).
The token_provider is the relay's existing synchronous function returning a Naver OAuth token string.
"""
from collections import defaultdict
from threading import RLock
from hmac import compare_digest
import requests
import os
import time

API=os.environ.get('NAVER_COMMERCE_BASE_URL','https://api.commerce.naver.com/external').rstrip('/')


def install_market_routes(app, token_provider, shared_token):
    from fastapi import Header, HTTPException
    if not isinstance(shared_token,str) or not shared_token:
        raise ValueError('RELAY_SHARED_TOKEN required')
    lock=RLock()
    request_lock=RLock()
    last_started=None
    def auth(authorization):
        if not compare_digest(authorization or '', 'Bearer '+shared_token):
            raise HTTPException(401,'Unauthorized')
    def number(x):
        s=str(x)
        if not s.isdigit() or int(s)<=0: raise HTTPException(400,'Invalid product or option number')
        return s
    def api(method,path,body=None):
        # Limit market API starts to one per second, shared across market requests.
        # No automatic retry of writes (or 429); the caller must inspect actual state.
        nonlocal last_started
        with request_lock:
            token=token_provider()
            if not isinstance(token,str) or not token: raise HTTPException(503,'Naver token unavailable')
            if last_started is not None:
                delay=1.0-(time.monotonic()-last_started)
                if delay>0: time.sleep(delay)
            last_started=time.monotonic()
            try:
                response=requests.request(method,API+path,headers={'Authorization':'Bearer '+token},json=body,timeout=30)
            except requests.RequestException:
                raise HTTPException(502,'Naver connection failed. Verify actual stock before retrying.')
        if not response.ok:
            headers=getattr(response,'headers',{})
            trace=headers.get('GNCP-GW-Trace-ID','')
            if response.status_code==429:
                hint=headers.get('Retry-After','')
                raise HTTPException(429,f'네이버 API 호출 제한(429). 자동 재시도하지 않습니다. 실제 반영 여부를 확인하세요. Retry-After={hint}; trace={trace}')
            raise HTTPException(502,f'Naver HTTP {response.status_code}; trace={trace}')
        if not response.content: return {}
        return response.json()
    def read_one(p):
        p=number(p)
        data=api('GET',f'/v2/products/channel-products/{p}')
        origin=data.get('originProduct') or {}; channel=data.get('smartstoreChannelProduct') or {}
        # The channel detail can omit the origin ID; resolve through official list query if necessary.
        oid=data.get('originProductNo') or origin.get('originProductNo') or channel.get('originProductNo')
        if not oid:
            result=api('POST','/v1/products/search',{'searchKeywordType':'CHANNEL_PRODUCT_NO','channelProductNos':[int(p)],'page':1,'size':10})
            for product in result.get('contents',[]):
                for c in product.get('channelProducts',[]):
                    if str(c.get('channelProductNo'))==p:
                        oid=product.get('originProductNo') or c.get('originProductNo')
                        break
                if oid: break
        if not oid: raise HTTPException(422,'Could not resolve originProductNo from channelProductNo')
        info=(origin.get('detailAttribute') or {}).get('optionInfo') or {}
        groups=info.get('optionCombinationGroupNames') or {}
        if not str(groups.get('optionGroupName1') or '').strip().startswith('상품 골라담기'):
            raise HTTPException(422,'Product option group is not 상품 골라담기')
        if any(groups.get(k) for k in ('optionGroupName2','optionGroupName3','optionGroupName4')):
            raise HTTPException(422,'Only single-group combination options are supported in V1')
        rows=[]
        for o in info.get('optionCombinations') or []:
            label=o.get('optionName1')
            if not label or not isinstance(o.get('stockQuantity'),int): raise HTTPException(422,'Malformed option')
            rows.append({'product':p,'origin':number(oid),'id':number(o.get('id')),'label':label,'stock':o['stockQuantity'],'price':o.get('price',0),'enabled':o.get('usable',True) is True,'base':origin.get('salePrice')})
        if not rows: raise HTTPException(422,'No combination options')
        return rows
    @app.post('/naver/market/options/read')
    def market_options_read(body:dict, authorization:str=Header(default='')):
        auth(authorization)
        products=body.get('products')
        if not isinstance(products,list) or not 1<=len(products)<=20 or len({str(p) for p in products})!=len(products): raise HTTPException(400,'Invalid products')
        with lock:
            return {'ok':True,'options':[o for p in products for o in read_one(p)]}
    @app.post('/naver/market/options/update')
    def market_options_update(body:dict, authorization:str=Header(default='')):
        auth(authorization)
        changes=body.get('changes')
        if not isinstance(changes,list) or not 1<=len(changes)<=500: raise HTTPException(400,'Invalid changes')
        grouped=defaultdict(list); seen=set()
        for c in changes:
            p,i=number(c.get('product')),number(c.get('id'))
            if (p,i) in seen or type(c.get('stock')) is not int or type(c.get('expected')) is not int or not 0<=c['stock']<=99999999: raise HTTPException(400,'Invalid or duplicated stock change')
            seen.add((p,i)); grouped[p].append(c)
        with lock:
            # All products must pass preflight before any write. Re-read each immediately before updating.
            def build(p,cs):
                current={o['id']:o for o in read_one(p)}; out=[]; origin=None
                for c in cs:
                    o=current.get(str(c['id']))
                    if not o or o['label']!=c.get('label') or o['origin']!=str(c.get('origin')) or o['stock']!=c['expected']:
                        raise HTTPException(409,'Option ID/name/stock changed. Refresh and verify stock; do not blindly retry.')
                    origin=o['origin']; out.append({'id':int(o['id']),'stockQuantity':c['stock']})
                return origin,out
            for p,cs in grouped.items(): build(p,cs)
            completed=[]
            for p,cs in grouped.items():
                try:
                    origin,opts=build(p,cs)
                    api('PUT',f'/v1/products/origin-products/{origin}/option-stock',{'optionInfo':{'optionCombinations':opts}})
                    completed.append(p)
                except HTTPException as e:
                    raise HTTPException(e.status_code, f'Completed channel products: {completed}; current result uncertain: {p}; {e.detail}')
            return {'ok':True,'sent':len(changes),'completed':completed}
