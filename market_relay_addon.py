"""Mac mini FastAPI relay extension (not imported by Streamlit).
Install on the existing relay and call install_market_routes(app, token_provider, shared_token).
The token_provider is the relay's existing synchronous function returning a Naver OAuth token string.
"""
from collections import defaultdict
from threading import RLock
from hmac import compare_digest
import requests
import os
from copy import deepcopy

API='https://api.commerce.naver.com/external'


def install_market_routes(app, token_provider, shared_token):
    from fastapi import Header, HTTPException
    if not isinstance(shared_token,str) or not shared_token:
        raise ValueError('RELAY_SHARED_TOKEN required')
    lock=RLock()
    def auth(authorization):
        if not compare_digest(authorization or '', 'Bearer '+shared_token):
            raise HTTPException(401,'Unauthorized')
    def number(x):
        s=str(x)
        if not s.isdigit() or int(s)<=0: raise HTTPException(400,'Invalid product or option number')
        return s
    def api(method,path,body=None):
        token=token_provider()
        if not isinstance(token,str) or not token: raise HTTPException(503,'Naver token unavailable')
        try:
            response=requests.request(method,API+path,headers={'Authorization':'Bearer '+token},json=body,timeout=30)
        except requests.RequestException:
            raise HTTPException(502,'Naver connection failed. Verify actual stock before retrying.')
        if not response.ok:
            raise HTTPException(502,f'Naver HTTP {response.status_code}; trace={response.headers.get("GNCP-GW-Trace-ID", "")}')
        if not response.content: return {}
        return response.json()
    def read_one(p, full=False):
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
            rows.append({'product':p,'origin':number(oid),'id':number(o.get('id')),'label':label,'stock':o['stockQuantity'],'price':o.get('price',0),'enabled':o.get('usable',True) is True})
        if not rows: raise HTTPException(422,'No combination options')
        return (rows,data) if full else rows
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

    @app.post('/naver/market/options/structure')
    def market_options_structure(body:dict, authorization:str=Header(default='')):
        auth(authorization)
        # Full-product PUT is opt-in until the seller verifies a test product.
        if os.environ.get('MARKET_ENABLE_STRUCTURE_EDIT','').strip()!='1':
            raise HTTPException(403,'Full option editing is disabled. Test a non-live product before enabling.')
        p=number(body.get('product'))
        expected,desired=body.get('expected'),body.get('desired')
        if not isinstance(expected,list) or not isinstance(desired,list) or not 1<=len(expected)<=500 or not 1<=len(desired)<=500:
            raise HTTPException(400,'Invalid full option list')
        def clean(r, allow_new):
            if not isinstance(r,dict): raise HTTPException(400,'Invalid option')
            i=r.get('id'); name=r.get('label'); q=r.get('stock'); price=r.get('price'); enabled=r.get('enabled')
            if i is None and allow_new: pass
            else: i=number(i)
            if not isinstance(name,str) or not name.strip() or len(name)>50 or any(x in name for x in ('\r','\n','\t')) or type(q) is not int or not 0<=q<=99999999 or type(price) is not int or not -99999999<=price<=99999999 or type(enabled) is not bool:
                raise HTTPException(400,'Invalid option fields')
            return {'id':i,'label':name,'stock':q,'price':price,'enabled':enabled}
        expected=[clean(r,False) for r in expected]; desired=[clean(r,True) for r in desired]
        old={r['id']:r for r in expected}; kept={r['id']:r for r in desired if r['id'] is not None}
        if len(old)!=len(expected) or len(kept)!=sum(r['id'] is not None for r in desired) or not set(kept)<=set(old) or len({r['label'].strip() for r in desired})!=len(desired):
            raise HTTPException(400,'Duplicate or foreign option')
        for i,r in old.items():
            n=kept.get(i)
            if n is None or n['label']!=r['label']:
                if r['stock']!=0: raise HTTPException(409,'Set affected option stock to zero first')
            if n and any(n[k]!=r[k] for k in ('stock','price','enabled')): raise HTTPException(400,'Stock/price/usable edits must not be mixed with structural edits')
        for r in desired:
            if r['id'] is None and (r['stock']!=0 or r['label'] in {o['label'] for o in expected}):
                raise HTTPException(400,'New options must have zero stock and a new name')
        if expected==desired: raise HTTPException(400,'No structural changes')
        if any(r['stock'] for r in expected):
            raise HTTPException(409,'Full option edit requires zero stock for every option of the selected product. Set stock to zero and refresh first.')
        with lock:
            rows,data=read_one(p,full=True)
            current=[clean(r,False) for r in rows]
            if {r['id']:r for r in current}!=old: raise HTTPException(409,'Options or stock changed. Refresh and review.')
            origin=data.get('originProduct'); channel=data.get('smartstoreChannelProduct')
            if not isinstance(origin,dict) or not isinstance(channel,dict) or not origin.get('detailAttribute'):
                raise HTTPException(422,'Full product detail not available')
            # Keep all returned product fields. No partial request to a full PUT.
            payload={'originProduct':deepcopy(origin),'smartstoreChannelProduct':deepcopy(channel)}
            if data.get('windowChannelProduct'):
                raise HTTPException(422,'Multi-channel product not supported by this option editor')
            info=payload['originProduct']['detailAttribute']['optionInfo']
            if any(info.get(k) for k in ('optionSimple','optionStandards','optionCustom')):
                raise HTTPException(422,'Only one combination option group is supported')
            # No implicit edits of SKU-connected or fulfillment-managed options.
            for o in info['optionCombinations']:
                if any(v for k,v in o.items() if 'sku' in k.lower() or 'fulfillment' in k.lower()):
                    raise HTTPException(422,'SKU/fulfillment option not supported')
            delivery=origin.get('deliveryInfo') or {}
            if delivery.get('deliveryAttributeType') not in (None,'NORMAL','TODAY','OPTION_TODAY'):
                raise HTTPException(422,'Special delivery type not supported by full option editor')
            originals={str(o['id']):o for o in info['optionCombinations']}
            options=[]
            for r in desired:
                if r['id'] is None:
                    o={'optionName1':r['label'],'stockQuantity':0,'price':r['price'],'usable':r['enabled']}
                else:
                    o=deepcopy(originals[r['id']]); o['optionName1']=r['label']
                options.append(o)
            info['optionCombinations']=options
            # SmartEditor / SmartDataOne detail may require omission, not resubmission.
            # Require operator confirmation of the full-product compatibility before opt-in.
            if os.environ.get('MARKET_KEEP_DETAIL_BY_OMISSION','').strip()=='1':
                payload['originProduct'].pop('detailContent',None)
            api('PUT',f'/v2/products/channel-products/{p}',payload)
            # No retry/rollback on uncertain response. Verify actual option composition.
            after=read_one(p)
            signature=lambda rs: sorted((r['label'],r['stock'],r['price'],r['enabled']) for r in rs)
            if signature(after)!=signature(desired):
                raise HTTPException(409,'Write sent, but resulting option list differs. Inspect seller center before retry.')
            return {'ok':True,'options':after}
